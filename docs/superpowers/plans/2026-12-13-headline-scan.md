# Headline Scan View Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A dense, genre-grouped one-line headline view where `Space` / a button marks exactly the visible rows read and advances one screen.

**Architecture:** Two new backend endpoints — a column-only, unpaginated `GET /api/articles/headlines` and an id-based `POST /api/articles/mark-read` that issues one `UPDATE` touching only changed rows. The frontend adds a `HeadlineList` component rendered by `ArticleList` in place of the card list when the per-device mode is `headline`; grouping is a pure function over the headline rows and the existing `genre-counts` tree.

**Tech Stack:** FastAPI + SQLAlchemy async + SQLite (pytest / pytest-asyncio / httpx `ASGITransport`), React 19 + TanStack Query + Tailwind v4.

**Spec:** `docs/superpowers/specs/2026-12-13-headline-scan-design.md`

## Global Constraints

- Never mark an article read whose row was not fully visible on screen (spec anti-goal).
- Never load `Article.content` in either new endpoint; select columns explicitly (FTS triggers re-index every updated row — update only rows whose `is_read` actually changes).
- Dismissed articles (`dismissed_at IS NOT NULL`) are excluded from both endpoints.
- Headline cap: `HEADLINES_MAX = 2000`; mark-read body `ids` length 1..2000.
- `read_at` = UTC ISO timestamp when marked read, `NULL` when marked unread (same as `PATCH /articles/{id}`).
- localStorage key `snoreader_list_mode`, values `'card' | 'headline'`, default `'card'`.
- Comments in Japanese, identifiers in English. No `console.log` left in.
- Release as v0.19.0: bump `backend/pyproject.toml` + `frontend/package.json`, regenerate `uv.lock` / `package-lock.json` (AGENTS.md workflow governs branch/PR/merge/tag/deploy).

## Decisions made while planning (not in the spec)

- **Space vs. reader**: in headline mode `Space` is always page-forward; `ArticleReader` gets a `spaceScroll?: boolean` prop (default `true`) and `ArticleList` passes `false` in headline mode. An opened article is scrolled with trackpad/mouse there. (Spec required the two not to both fire.)
- **`Enter`** keeps its current meaning (open original in a new tab); selecting a row (`click`, `j`/`k`) opens the reader as today. The spec line "Enter opens the reader" was imprecise.
- **Advance amount**: scroll so the first row that was *not* fully visible becomes the top row (`scrollTop += lastFullyVisible.bottom - container.top`). This guarantees no row is skipped between pages.
- **Button placement**: the page-forward bar sits *outside* the scroll container (below it in the flex column), and group headers are not sticky — anything overlapping the scroll area would make a "visible" row actually covered.
- **Availability**: headline mode applies only to the plain list views — not Recommend / Unrecommended / Saved / Dismissed / extract-failed, and not while a search query is active (those fall back to cards; the toggle is hidden there).
- **Group order**: flatten `GET /articles/genres` — for each top node in order: its `children` in order, then the node's own key if `direct_count > 0` or it has no children. Rows whose `genre` is null or not in that order (e.g. unread *saved* articles, which genre-counts excludes) go into a final `その他` group, merged with `other`.

## Review Focus

1. A row half-hidden at the bottom of the viewport when Space is pressed → must stay unread and become the top row of the next screen.
2. Rows the user scrolled past with the trackpad → must stay unread (bold) after the next Space.
3. Article opened in the reader from headline mode → its row must turn dim immediately (cache merge into `['headlines']`), without the list reshuffling.
4. Undo after a page-forward that included an already-read row → must restore only the rows that page-forward changed.
5. Space when the list is at the very end → marks the remaining visible rows and shows `すべて確認しました`, never throws or loops.

---

### Task 1: `GET /api/articles/headlines`

**Files:**
- Modify: `backend/app/schemas.py` (add after `PaginatedArticles`)
- Modify: `backend/app/routers/articles.py` (new route placed directly after `get_genre_counts`, i.e. before `/articles/{article_id}` routes)
- Test: `backend/tests/test_headlines.py` (copy the `client` fixture and `_make_feed` / `_make_article` helpers pattern from `tests/test_dismiss.py`)

**Interfaces:**
- Produces: `HeadlineOut(id: int, title: str, feed_title: str | None, published_at: str | None, genre: str | None, is_read: bool, is_saved: bool)`; `HeadlinesResponse(items: list[HeadlineOut], truncated: bool)`; route `GET /api/articles/headlines?feed_id&is_read&genre&genre_exact` → `HeadlinesResponse`, ordered `published_at DESC` (NULLs last is fine either way, but deterministic: tie-break `id DESC`).

- [ ] **Step 1: Write failing tests**

```python
async def test_headlines_returns_light_rows_excluding_dismissed(client):
    # seed: 3 articles (one dismissed_at set, one is_read=True)
    res = await client.get("/api/articles/headlines", params={"is_read": "false"})
    body = res.json()
    assert body["truncated"] is False
    assert [i["title"] for i in body["items"]] == ["new", "old"]  # published_at desc, dismissed & read excluded
    assert set(body["items"][0]) == {"id", "title", "feed_title", "published_at", "genre", "is_read", "is_saved"}
    assert body["items"][0]["feed_title"] == "Test Feed"

async def test_headlines_genre_filter_includes_descendants(client):
    # use seeded genres (reclassify_all as in test_dismiss._seed_articles); genre="sports" returns both baseball+soccer rows
    ...

async def test_headlines_truncated_flag(client, monkeypatch):
    monkeypatch.setattr(articles_router, "HEADLINES_MAX", 2)
    # seed 3 unread → len(items) == 2 and truncated is True
```

- [ ] **Step 2: Run** `cd backend && uv run pytest tests/test_headlines.py -v` → FAIL (404).
- [ ] **Step 3: Implement** the schemas and route. Module constant `HEADLINES_MAX = 2000` in `routers/articles.py`. Select `Article.id, title, published_at, genre, is_read, is_saved, Feed.title` only; filter semantics copied from `list_articles` (`genre_keys` lazy import, `dismissed_at IS NULL`). Fetch `HEADLINES_MAX + 1` rows to compute `truncated`.
- [ ] **Step 4: Run** the file → PASS; then full `uv run pytest` → PASS.
- [ ] **Step 5: Commit** `feat: add headlines endpoint for scan view`

### Task 2: `POST /api/articles/mark-read`

**Files:**
- Modify: `backend/app/schemas.py`, `backend/app/routers/articles.py` (place next to `mark-all-read`)
- Test: `backend/tests/test_headlines.py`

**Interfaces:**
- Produces: `MarkReadRequest(ids: list[int] = Field(min_length=1, max_length=2000), is_read: bool = True)`; `POST /api/articles/mark-read` → `{"updated": int, "ids": list[int]}` where `ids` are exactly the rows whose `is_read` changed (Undo replays these with `is_read: false`).

- [ ] **Step 1: Write failing tests**

```python
async def test_mark_read_changes_only_unread_and_returns_changed_ids(client):
    # a1 unread, a2 already read, a3 dismissed+unread
    res = await client.post("/api/articles/mark-read", json={"ids": [a1, a2, a3]})
    assert res.json() == {"updated": 1, "ids": [a1]}
    # a1 now is_read with read_at set; a3 still unread (dismissed protected)

async def test_mark_read_false_reverts_and_clears_read_at(client):
    # after marking a1 read, {"ids":[a1], "is_read": false} → updated 1, a1.read_at is None

async def test_mark_read_rejects_empty_ids(client):
    assert (await client.post("/api/articles/mark-read", json={"ids": []})).status_code == 422
```

- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement**: first `select(Article.id)` with `id IN ids AND is_read != body.is_read AND dismissed_at IS NULL`, then one `update(Article).where(Article.id.in_(changed))` setting `is_read`, `read_at`; return sorted changed ids. Never instantiate ORM `Article` objects.
- [ ] **Step 4: Run** file + full suite → PASS.
- [ ] **Step 5: Commit** `feat: add id-based mark-read endpoint`

### Task 3: Frontend data layer

**Files:**
- Modify: `frontend/src/types/index.ts`, `frontend/src/api/client.ts`, `frontend/src/hooks/useArticles.ts`

**Interfaces:**
- Consumes: Task 1/2 endpoints.
- Produces:
  - types `Headline` (fields of `HeadlineOut`), `HeadlinesResponse { items: Headline[]; truncated: boolean }`
  - `api.getHeadlines(filters: ArticleFilters): Promise<HeadlinesResponse>` (sends `feed_id`, `is_read`, `genre`, `genre_exact` only)
  - `api.markRead(ids: number[], isRead: boolean): Promise<{ updated: number; ids: number[] }>`
  - `useHeadlines(filters: ArticleFilters, enabled: boolean)` — query key `['headlines', filters]`, `staleTime: Infinity`, `refetchOnMount: false`, no `refetchInterval` (frozen snapshot, like `freezeList`).
  - `useMarkRead()` — mutation `({ ids, isRead })`; `onSuccess` sets `is_read` for returned ids in every `['headlines']` cache and every `['articles']` infinite cache via `setQueriesData`, and invalidates `feeds`, `genre-counts`, `recommended-count`, `unrecommended-count`.
  - `useUpdateArticle` `onSuccess` additionally merges `is_read` / `is_saved` from `result` into `['headlines']` caches (Review Focus 3).

- [ ] **Step 1: Implement** the above.
- [ ] **Step 2: Verify** `cd frontend && npm run build && npm run lint` → both succeed.
- [ ] **Step 3: Commit** `feat: add headline query and mark-read hooks`

### Task 4: `HeadlineList` + mode toggle + page-forward

**Files:**
- Create: `frontend/src/components/articles/headlineGroups.ts`
- Create: `frontend/src/components/articles/HeadlineList.tsx`
- Modify: `frontend/src/components/articles/ArticleList.tsx`, `frontend/src/components/articles/ArticleReader.tsx`

**Interfaces:**
- Consumes: Task 3 hooks/types; `GenreCountOut` tree from `useGenreCounts()`.
- Produces:
  - `groupHeadlines(items: Headline[], genreTree: GenreCount[] | undefined): { key: string; label: string; items: Headline[] }[]` — order per "Group order" decision above; empty groups omitted; final group key `'other'`, label `'その他'`.
  - `HeadlineList` props: `{ items: Headline[]; groups: ReturnType<typeof groupHeadlines>; selectedId: number | null; onSelect(id: number): void; scrollRef: RefObject<HTMLDivElement> }`; each row has `data-headline-id`, read rows `opacity-60` + normal weight, unread bold; row text `title ─ feed_title · timeAgo(published_at)` single line truncated; ☆/★ toggles save via `useUpdateArticle` with `stopPropagation`.
  - `ArticleReader` prop `spaceScroll?: boolean` (default `true`); when `false` its Space listener is not registered.

- [ ] **Step 1: Mode state in `ArticleList`**: `listMode` from localStorage `snoreader_list_mode`; `headlineAvailable = !filters.recommended && !filters.unrecommended && !filters.is_saved && !filters.dismissed && !filters.extract_failed && !isSearching`; `isHeadline = listMode === 'headline' && headlineAvailable`. Toolbar: `カード | 見出し` pair using `filterBtnClass`, shown only when `headlineAvailable`. When `isHeadline`, render `HeadlineList` inside the existing scroll container (`listRef`) instead of the card map, and `displayArticles`-based `j/k` navigation uses the flattened group order (expose a `headlineOrder: number[]` and use it for prev/next when `isHeadline`).
- [ ] **Step 2: Page-forward** `advancePage()` in `ArticleList`:
  - rows = `listRef.current.querySelectorAll('[data-headline-id]')`; fully visible = `rect.top >= box.top && rect.bottom <= box.bottom`.
  - ids = fully visible rows that are unread in the cache; if non-empty → `markRead.mutate({ ids, isRead: true }, { onSuccess: r => setLastMarked(r.ids) })`.
  - then `listRef.current.scrollTop += lastFullyVisible.bottom - box.top`; if already at bottom (`scrollTop + clientHeight >= scrollHeight - 1`) show `すべて確認しました` in the bar instead of scrolling.
  - `Space` (no modifiers, same INPUT/TEXTAREA/modalOpen guards) calls it when `isHeadline`; `Shift+Space` is ignored in headline mode.
- [ ] **Step 3: Bottom bar** (outside the scroll container, only when `isHeadline`): button `✓ ここまで既読にして次へ (Space)`, remaining unread count from the cache, and when `lastMarked` is non-empty an `元に戻す (n件)` button calling `markRead.mutate({ ids: lastMarked, isRead: false })` then clearing it. Clear `lastMarked` on filter change (same effect that clears `lastDismissed`). If the response was `truncated`, show `先頭 2000 件のみ表示`.
- [ ] **Step 4: Reader** — pass `spaceScroll={!isHeadline}` to `ArticleReader`.
- [ ] **Step 5: Verify** `npm run build && npm run lint` pass; then in the browser (`make dev`, Playwright or manual) check each Review Focus item 1–5 on the Unread view and on mobile width (375px): bar visible, rows tappable, reader overlay unchanged.
- [ ] **Step 6: Commit** `feat: add headline scan view with page-forward read`

### Task 5: Docs and release prep

**Files:**
- Modify: `README.md`, `README.ja.md`, `CLAUDE.md` (Keyboard Shortcuts + Frontend section: one paragraph on `HeadlineList`/mode/Space semantics), `backend/pyproject.toml`, `frontend/package.json`, `backend/uv.lock`, `frontend/package-lock.json`

- [ ] **Step 1:** Add `Space` (headline mode: mark visible read & next screen) to both READMEs' shortcut tables and CLAUDE.md's Keyboard Shortcuts; short feature description in both READMEs.
- [ ] **Step 2:** Bump to `0.19.0` in both manifests; `cd backend && uv lock`; `cd frontend && npm install --package-lock-only`.
- [ ] **Step 3: Verify** `cd backend && uv run pytest` and `cd frontend && npm run build` pass.
- [ ] **Step 4: Commit** `docs: document headline scan view (v0.19.0)`; then continue with AGENTS.md steps (PR, `--no-ff` merge, tag `v0.19.0`, push, `make deploy`, confirm new PID and `http://localhost:8000/api/articles/headlines?is_read=false` responds).
