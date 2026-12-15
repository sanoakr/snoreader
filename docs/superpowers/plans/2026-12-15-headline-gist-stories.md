# Headline Gist Lines and Story Bundles Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Under every unread headline, show a one-line LLM gist. Bundle articles about the same story without collapsing them. Replace the paged headline view with one continuous list that ends in a "mark everything unchecked read" button.

**Architecture:** A new background Phase 5 makes one LLM call per unread, summarized article. The call returns the gist and either an existing story or a new one. The result is stored in `articles.gist` / `articles.story_id` and a new `stories` table, so bundles never reshuffle. `GET /articles/headlines` carries the new fields. The frontend builds bundles from the frozen snapshot. It drops the v0.20–v0.22 paging and keeps 後で読む checks in `sessionStorage`.

**Tech Stack:**
- Backend: FastAPI, SQLAlchemy async, SQLite, pytest-asyncio, OpenAI-compatible LLM via `app.ai.llm_client.chat_completion`
- Frontend: React 19, TanStack Query, Tailwind v4

**Spec:** `docs/superpowers/specs/2026-12-15-headline-gist-stories-design.md`

## Global Constraints

- The gist is Japanese, at most `MAX_GIST_LENGTH = 60` chars, never equal to the title.
- Candidate stories:
  - same **top-level** genre: the parent key if the leaf has a parent, else the leaf itself
  - within **±72 h** (`STORY_WINDOW_HOURS = 72`) of the article's own `published_at`, falling back to `fetched_at`
  - newest first, capped at `MAX_STORY_CANDIDATES = 30`
  - up to 3 member titles each (`STORY_SAMPLE_TITLES = 3`)
- Bundle only same concrete event or matter (follow-ups and other outlets included). Never bundle on a merely similar topic.
- Stored gists and stories are never regenerated. `GIST_PROMPT_VERSION = "gist-v1"` only records which prompt wrote a row.
- Phase 5 targets only `ai_summary IS NOT NULL AND gist IS NULL AND is_read = 0 AND dismissed_at IS NULL`, `published_at DESC`.
  - It runs on lane `bulk` at `PRIORITY_BACKGROUND`, in **one** loop.
  - It keeps its own backoff dict `_gist_skip_until`.
- One UPDATE per article with `gist`, `story_id` and `gist_version` (FTS trigger cost). Write nothing if the article was deleted meanwhile.
- A bundle is shown only when **≥ 2** members are in the snapshot. Bundles are never collapsed: every member keeps its own row.
- Nothing becomes read except by a deliberate action. The bulk button sits **only at the end of the list**.
- Routers and services import `app.ai.*` lazily (inside functions).
- Tests mock the LLM and never touch a live server.
- Frontend verification:
  - `npm run build` passes.
  - `npm run lint` shows no problems beyond the baseline **24 (22 errors, 2 warnings)**.
  - Playwright against a DB copy on :8001, never the production DB.
- Release per `AGENTS.md`:
  - version **0.23.0** in `backend/pyproject.toml` and `frontend/package.json`, and regenerate both lockfiles
  - tag `v0.23.0`
  - update README EN/JA
  - update CLAUDE.md (local only)

## Review Focus

1. **LLM output that is not clean JSON:**
   - a ```json fence
   - leading prose
   - `"story": "12"` as a string
   - `"story": 12` where 12 is not a candidate

   Expected: parse what can be parsed; an unknown id becomes "new". Pinned in Task 2.
2. **Article whose genre is NULL or `other`** (`other` has no `genres` row). Expected: it gets a gist. Its candidates are stories whose members have the same top-level key, with `other`/NULL as their own bucket. It never crashes on a missing parent. Pinned in Task 3.
3. **Article deleted (cleanup or dedup) while its LLM call runs.** Expected: no write and no orphan story insert. Pinned in Task 3.
4. **後で読む checks that refer to ids no longer in the snapshot** (stale `sessionStorage` after a re-fetch). Expected: the bulk count and the ids sent are computed only from the current snapshot's unread, unchecked rows. Checked in Task 6 (Playwright).
5. **Genre- or feed-scoped view where a story has members outside the scope.** Expected: the bundle shows and acts only on members in the snapshot, and its count is the shown count. Pinned by the pure function in Task 5 (verified via Playwright, since there is no frontend test runner).

---

### Task 1: Data model — `stories` table and article columns

**Files:**
- Modify: `backend/app/models.py`
  - add `Story`
  - add `Article.gist`, `Article.story_id`, `Article.gist_version`
- Modify: `backend/app/main.py`, the lifespan `ALTER TABLE` block near lines 78–110
- Test: `backend/tests/test_gist_columns.py`

**Interfaces:**
- Produces:
  - `class Story(Base)`, `__tablename__ = "stories"`, with columns:
    - `id: int` PK
    - `genre: str | None`
    - `label: str` NOT NULL
    - `created_at: str` (default `_utcnow`)
    - `last_article_at: str | None`
  - `Article.gist: str | None` (Text)
  - `Article.story_id: int | None` (FK `stories.id`, `ondelete="SET NULL"`)
  - `Article.gist_version: str | None`

- [ ] **Step 1: Write the failing test.** `test_lifespan_adds_gist_columns_to_existing_db`:
  - Create an `articles` table without the three columns, using the same pattern as `tests/test_reference_columns.py`.
  - Run lifespan.
  - Assert that `PRAGMA table_info(articles)` contains `gist`, `story_id` and `gist_version`.
  - Assert that `stories` exists.
- [ ] **Step 2:** Run `cd backend && uv run pytest tests/test_gist_columns.py -v`. Expected: FAIL.
- [ ] **Step 3:** Add the model and the migration. `ALTER TABLE articles ADD COLUMN story_id INTEGER REFERENCES stories(id) ON DELETE SET NULL` (SQLite allows a REFERENCES clause on ADD COLUMN when the default is NULL). `create_all` creates `stories`.
- [ ] **Step 4:** Run the test, then the full suite with `uv run pytest`. Expected: all PASS.
- [ ] **Step 5:** Commit: `feat: add stories table and gist columns`.

### Task 2: `app/ai/gist_writer.py` — prompt, parse, validate

**Files:**
- Create: `backend/app/ai/gist_writer.py`
- Test: `backend/tests/test_gist_writer.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) class StoryCandidate`, with fields:
    - `id: int`
    - `label: str`
    - `titles: list[str]`
  - `@dataclass(frozen=True) class GistResult`, with fields:
    - `gist: str`
    - `story_id: int | None`: an existing candidate
    - `new_label: str | None`: set when a new story is created
    - Exactly one of `story_id` and `new_label` is set, or both are None if the story part was unusable.
  - `def parse_gist_output(raw: str, title: str, candidate_ids: set[int]) -> GistResult | None`: pure.
  - `async def write_gist(title: str, summary: str, candidates: list[StoryCandidate], *, priority: int, lane: str) -> GistResult | None`: calls `chat_completion` and parses.
  - Constants `MAX_GIST_LENGTH = 60`, `GIST_PROMPT_VERSION = "gist-v1"`.

- [ ] **Step 1: Write the failing tests** (`parse_gist_output`, `title="ヨドバシ 顧客メアド1043万件流出"`, `ids={3, 7}`):
  - `test_parse_existing_story`: `'{"gist":"外部連携システム経由、配信停止中","story":7}'` → `GistResult("外部連携システム経由、配信停止中", 7, None)`
  - `test_parse_new_story_with_label`: `'{"gist":"…","story":"new","label":"ヨドバシ情報流出"}'` → `story_id=None, new_label="ヨドバシ情報流出"`
  - `test_parse_new_story_empty_label_uses_title`: `label=""` → `new_label == title`
  - `test_parse_unknown_story_id_becomes_new`: `"story": 99` → `story_id=None, new_label == title`
  - `test_parse_story_id_as_string`: `"story": "3"` → `story_id=3`
  - `test_parse_fenced_and_prose`: the JSON is wrapped in a ```json fence with a leading sentence → parsed
  - `test_parse_strips_think_leak`: `"<think>…</think>{...}"` → parsed
  - `test_parse_rejects_gist_equal_to_title`, `test_parse_rejects_empty_gist`, `test_parse_rejects_overlong_gist` (61 chars) → `None`
  - `test_parse_story_part_garbage_keeps_gist`: valid gist with `"story": {"x":1}` → `GistResult(gist, None, None)`
  - `test_write_gist_sends_candidates`: monkeypatch `chat_completion` and capture the messages. The user message contains each candidate's `id`, `label` and titles. It is called with the passed `lane`/`priority`.
  - `test_write_gist_llm_none_returns_none`
- [ ] **Step 2:** Run `uv run pytest tests/test_gist_writer.py -v`. Expected: FAIL (module missing).
- [ ] **Step 3: Implement.**
  - The prompt is in English with a Japanese output rule, following `question_suggester.py`. It covers:
    - JSON only, with keys `gist`/`story`/`label`
    - the gist adds what the title does not say (what is new, who it concerns) and never restates the title
    - bundle only the same concrete event (follow-ups and other outlets count); two different companies' leaks are two stories
    - `"new"` when nothing matches
  - The summary input is the `ai_summary` text as-is (already short).
  - Parse by taking the outermost `{…}` after stripping `<think>…</think>`.
- [ ] **Step 4:** Run the tests. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: add gist writer LLM call with story assignment`.

### Task 3: Phase 5 in the background processor

**Files:**
- Modify: `backend/app/services/background_processor.py`
  - add `_gist_skip_until`
  - add `_story_candidates`
  - add `_process_phase5_one`
  - add `_phase5_loop`
  - register in `start()`
- Test: `backend/tests/test_background_phase5.py`, using the fixture pattern of `tests/test_background_phase3.py`

**Interfaces:**
- Consumes: Task 1 models; Task 2 `write_gist`, `StoryCandidate`, `GistResult`, `GIST_PROMPT_VERSION`.
- Produces:
  - `async def _story_candidates(session, article_genre: str | None, around: datetime) -> list[StoryCandidate]`
  - `async def _process_phase5_one() -> bool`: True means it did work or backed off; False means idle.
  - Top-level key: the parent's `key` via `Genre.parent_id`. A genre without a row (`other`, NULL) is its own key, with NULL and `other` treated as the same bucket.

- [ ] **Step 1: Write the failing tests.** Monkeypatch `app.ai.gist_writer.write_gist`.
  - `test_phase5_creates_new_story`:
    - Mock returns `GistResult("g", None, "件名")`.
    - Article: gist, `story_id` → new `Story(label="件名")`, `gist_version == "gist-v1"`.
    - `last_article_at` is set.
  - `test_phase5_joins_existing_story`:
    - Seed story S with one member (same genre, 10 h apart).
    - Assert that the mock received a candidate with `id == S.id`.
    - Mock returns `GistResult("g", S.id, None)` → `story_id == S.id`, and `S.last_article_at` is updated to the newer time.
  - `test_candidates_use_top_level_genre`:
    - Create parent `ai` with children `ai_llm` and `ai_claude`.
    - A member in `ai_claude` is a candidate for an `ai_llm` article.
    - A member in `security` is not.
  - `test_candidates_window_is_around_article_time`:
    - The article is published 2026-12-01.
    - A story member at 2026-11-30 is included; one at 2026-12-10 is excluded.
  - `test_candidates_other_and_null_share_bucket`: no crash, and the bucket is shared.
  - `test_phase5_skips_read_dismissed_and_unsummarized`: no target → returns False, and the mock is not called.
  - `test_phase5_gist_failure_backs_off_and_writes_nothing`: mock returns None → `gist` stays NULL, and the id is in `_gist_skip_until`.
  - `test_phase5_story_part_unusable_writes_gist_only`: `GistResult("g", None, None)` → gist written, `story_id` NULL, no story row.
  - `test_phase5_article_deleted_during_call_writes_nothing`: the mock deletes the article before returning → no story row is inserted.
- [ ] **Step 2:** Run `uv run pytest tests/test_background_phase5.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.**
  - Selection and the LLM call happen outside a held session, as in Phase 3.
  - The write happens in one session: re-`get` the article (return if missing), insert the story if new, set the 3 columns, update `stories.last_article_at = max(existing, article time)`, then commit.
  - Candidate SQL: join `stories` to member `articles`, filtered by the top-level key set (all genre keys sharing the parent) and by member time in `[around-72h, around+72h]`. Group by story and order by max member time desc, limit 30. Take ≤3 member titles per story, newest first.
  - Register **one** `_phase5_loop` task named `background-processor-phase5`, sleeping 10 s when idle like the others.
- [ ] **Step 4:** Run the tests, then the full suite. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: generate headline gists and story bundles in phase 5`.

### Task 4: Headlines API fields

**Files:**
- Modify: `backend/app/schemas.py`, `HeadlineOut`
- Modify: `backend/app/routers/articles.py`, `get_headlines` near line 187
- Test: `backend/tests/test_headlines.py`

**Interfaces:**
- Produces: `HeadlineOut` gains:
  - `gist: str | None`
  - `ai_summary: str | None`
  - `story_id: int | None`
  - `story_label: str | None`

  `story_label` comes from an outer join to `stories`. Still never select `content`.

- [ ] **Step 1:**
  - Update `test_headlines_returns_light_rows_excluding_dismissed`: the expected field set adds the four keys.
  - Add `test_headlines_include_story_label`: an article in story "件名" → `story_label == "件名"`; an article with no story → None.
- [ ] **Step 2:** Run `uv run pytest tests/test_headlines.py -v`. Expected: FAIL.
- [ ] **Step 3:** Add the columns and `outerjoin(Story, Story.id == Article.story_id)`.
- [ ] **Step 4:** Run it. Expected: PASS. Run the full suite. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: expose gist and story fields on headlines`.

### Task 5: Frontend — types, bundling, row rendering

**Files:**
- Modify: `frontend/src/types/index.ts`: `Headline` gains `gist`, `ai_summary`, `story_id`, `story_label`
- Modify: `frontend/src/components/articles/headlineGroups.ts`
  - add `bundleStories`
  - **remove** `pageGroups`, `HeadlinePageGroup` and `continued`
- Modify: `frontend/src/components/articles/HeadlineList.tsx`

**Interfaces:**
- Produces:
  - `type HeadlineEntry = { kind: 'row'; item: Headline } | { kind: 'story'; storyId: number; label: string; items: Headline[] }`
  - `interface HeadlineGroup { key; label; entries: HeadlineEntry[]; unread: number; total: number }`
  - `groupHeadlines(items, genreTree): HeadlineGroup[]`, which does the genre grouping, then the bundles:
    - a story with ≥ 2 members **in `items`** becomes one `story` entry
    - the entry is placed in the genre group of its newest member, at that member's position
    - members are newest first
  - `flattenEntries(groups): Headline[]`: display order, for `j/k` navigation
  - `HeadlineList` props: `{ groups, selectedId, onSelect, checked: Set<number>, onToggleCheck(id), onMarkStoryRead(ids: number[]) }`
- Row:
  - line 1: title and the meta line as today
  - line 2: the gist in `text-gray-500`, or as a fallback the first `ai_summary` line with its leading `・` stripped, dimmer and italic; nothing if neither exists
  - a ▸ toggle expands the full `ai_summary` (local `useState<Set<number>>`)
  - a 後で読む checkbox on the left; ★ stays
- Story entry:
  - header `■ {label}（{n}件）` with a button `この件を既読`
  - the button calls `onMarkStoryRead` with the members that are unread and not checked, and is disabled when that list is empty
  - members are indented (`pl-6`, with a left border)

- [ ] **Step 1:** Update the types and `groupHeadlines`/`flattenEntries`. Delete `pageGroups`.
- [ ] **Step 2:** Update `HeadlineList`.
- [ ] **Step 3:** Run `cd frontend && npm run build`. It is expected to fail only where `ArticleList.tsx` still uses the paging API, which Task 6 fixes. Do Tasks 5 and 6 back to back, and commit together after Task 6.

### Task 6: Frontend — continuous list, bulk read, Space scroll; remove paging

**Files:**
- Modify: `frontend/src/components/articles/ArticleList.tsx`
- Modify: `frontend/src/components/articles/ArticleReader.tsx`, only if the Space wiring requires it

**Interfaces:**
- Consumes: Task 5 `groupHeadlines`, `flattenEntries`, `HeadlineList` props; existing `useMarkRead`, `useHeadlines`.
- Remove:
  - `HEADLINE_PAGE_CANDIDATES`
  - `headlineFit` and its `useLayoutEffect`/`ResizeObserver` measuring
  - `headlineStart`, `headlineHistory`, `advancePage`, `prevHeadlinePage`, `goToHeadlinePage`
  - the page bar (前のページ / このページを既読にして次へ)
- Keep: the PC split with the draggable separator (`headlineSplit*`, `HEADLINE_LIST_MIN_PX`).
- Add:
  - `checked` state: a `Set<number>` persisted under `sessionStorage` key `snoreader_headline_checked` as a JSON array. It resets when the snapshot is re-fetched (`useHeadlines` `dataUpdatedAt` changes).
  - A bulk button at the end of the list: `✓ 印のない {n} 件を既読にする`.
    - `n` is the snapshot's rows with `!is_read && !checked.has(id)`.
    - It is disabled at 0 or while pending, and sends exactly those ids.
  - Undo (one level) replays the returned `ids` with `isRead: false`, reusing the existing `lastMarked` mechanism.
  - `Space` / `Shift+Space` in headline mode scroll the list container by `clientHeight * 0.9` down or up. Keep the `modalOpen` guard, keep `preventDefault`, and keep the reader's `spaceScroll={!isHeadline}`.
  - `j/k/Enter` walk `flattenEntries(groups)`.

- [ ] **Step 1:** Implement the removals and additions above.
- [ ] **Step 2:** Run `npm run build`. Expected: PASS. Run `npm run lint`. Expected: ≤ the baseline of 24 problems.
- [ ] **Step 3: Playwright check against a DB copy.**
  1. Back up the DB: `sqlite3 ../data/snoreader.db ".backup $S/copy.db"`.
  2. Fill in some gists and stories, by running Phase 5 with the real LLM on the copy or by inserting rows with SQL.
  3. Start the backend on :8001 with `SNOREADER_DATABASE_URL` pointing at the copy and `SNOREADER_LLM_BASE_URL=http://127.0.0.1:9/v1`. Run the Vite preview or dev server with its proxy aimed at :8001.

  Verify:
  - (a) Gist and fallback lines render, and ▸ expands the summary.
  - (b) A story with ≥ 2 members renders as a bundle, and "この件を既読" marks only its unchecked members.
  - (c) Check 2 rows, reload, and the checks persist. The bulk button count equals unread minus checked. After clicking, exactly those ids become read and the checked rows stay unread.
  - (d) Undo restores them.
  - (e) Review Focus 4: put a stale id in `sessionStorage`; the count is unaffected.
  - (f) Review Focus 5: in a genre-scoped view, a bundle counts only the shown members.
  - (g) Space scrolls the list and the PC split still drags.
  - (h) Mobile width 390px.

  Then kill the :8001 server and delete `copy.db*`.
- [ ] **Step 4:** Commit Tasks 5 and 6 together: `feat: continuous headline list with gists, story bundles and read-later checks`.

### Task 7: Docs and release

**Files:**
- Modify: `README.md`, `README.ja.md`
  - the headline view description
  - shortcut table: Space / Shift+Space now scroll in the headline view
- Modify: `CLAUDE.md` (local, not committed)
  - add Phase 5 to the background processor list
  - add `stories` to the data model
  - rewrite the headline view paragraph (no pages)
  - shortcut section
- Modify: `backend/pyproject.toml`, `frontend/package.json` → `0.23.0`, then `uv lock` and `npm install --package-lock-only`

- [ ] **Step 1:** Update the docs. Bump and lock.
- [ ] **Step 2:** Run `cd backend && uv run pytest` (all pass) and `cd frontend && npm run build` (pass).
- [ ] **Step 3:** Commit `chore: release v0.23.0`. Then follow AGENTS.md: PR, `--no-ff` merge, tag `v0.23.0`, push, delete the branch.
- [ ] **Step 4: Production (ask the owner before running).**
  1. `make deploy`, then `launchctl kickstart -k`, and confirm the new PID and `http://localhost:8000/api/feeds`.
  2. Watch the logs for Phase 5 progress, and count gists with `select count(*) from articles where gist is not null`.
- [ ] **Step 5: Turn off feed digest (owner's request, ask before running).**
  - Set `digest_interval_hours` to null on feeds 18 (IT連携マップ) and 19 (JP Incident Monitor) through `PATCH /api/feeds/{id}`, or the owner uses the 📰 toggle.
  - Feed 18 has 1 staged item left; `feed_digest.DEFAULT_DIGEST_HOURS` flushes it.
  - Tell the owner that from then on these feeds deliver individual articles. Feed 19 staged 1,034 entries since 2026-11-30, about 65/day, so unread inflow rises accordingly.
  - The digest code stays in place, so it can be re-enabled.
  - Update the memory note `project_feed_digest.md`.
