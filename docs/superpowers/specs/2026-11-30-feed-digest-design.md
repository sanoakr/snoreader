# Feed digest — design

Date: 2026-11-30. Status: approved by the owner in conversation (short design);
revised the same day, see "Revision" at the end.

## Intent

Some feeds publish many small items (JP Incident Monitor 10–47/day, IT連携マップ
セキュリティ情報 3–9/day). Read one by one they bury everything else. For feeds the
owner designates, fold each time window's items into **one article** whose body is a
list of linked titles, and never show the same item twice.

## Goals / non-goals / anti-goals

- Goal: per-feed opt-in digest, default window 6 hours, one digest article per closed
  window that has at least one item.
- Goal: an item that has been folded into a digest is never shown again, individually
  or in a later digest.
- Non-goal: summarising item bodies with the LLM (the list is titles and links only).
- Non-goal: digesting history that existed before the feed was switched on.
- Non-goal: Zero Wire. It publishes ~13 items/month (verified against the live feed on
  2026-11-30; SnoReader drops nothing), so a 6-hour window would hold 0–2 items. It stays
  as individual articles. Initial targets: feed 19 (Incident Monitor) and feed 18
  (IT連携マップ).
- Anti-goal: the same item reappearing after the next hourly fetch.
- Anti-goal: spending LLM time (extraction, summary, tags, chat chips) on items that are
  only ever shown as a title in a list, or on the digest article itself.

## Approaches considered

1. **Materialised digest article (chosen).** The fetch cycle creates a normal `Article`
   row. Read/unread, save, search (FTS) and the list/reader UI work unchanged.
2. Digest computed at read time as a virtual list item. Rejected: it has no row, so it
   cannot be marked read, saved, found by search, or counted as unread.
3. LLM-written digest summaries. Rejected: not requested, and it spends local-LLM queue
   time on a list that needs none.

For where the folded items live (within approach 1):

- Insert them as hidden `Article` rows and delete them when folded (first design).
  Rejected on inspection: `background_processor` does not look at `dismissed_at`, so
  every hidden item would be content-extracted and LLM-summarised before being deleted,
  and each insert/delete re-runs the FTS triggers.
- **Never create them as articles (chosen).** Items of a digest feed go straight into a
  small staging table; the same rows are the "already folded" record.

## Design

**Setting.** `feeds.digest_interval_hours INTEGER NULL` (NULL = off; the UI enables it
with 6). Added by the manual `ALTER TABLE` migration in `main.py` lifespan, exposed in
`FeedOut`, writable through the existing `PUT /feeds/{id}` (`FeedUpdate`; use
`model_fields_set` so an explicit `null` disables it). Valid range 1–24; the window
length must divide 24 so windows tile the day (1, 2, 3, 4, 6, 8, 12, 24). A toggle on
each feed row in the sidebar (next to ↻ and ×) switches it between off and 6.

**Staging table.** `digest_items(feed_id, guid, url, title, published_at, fetched_at,
digest_article_id NULL)`, primary key `(feed_id, guid)`, `feed_id` cascades on feed
delete. `fetch_feed` for a feed with `digest_interval_hours` set inserts each new entry
here (`ON CONFLICT DO NOTHING`) instead of into `articles`. Because the primary key
persists after folding (`digest_article_id` is set, the row is kept), the next hourly
fetch cannot re-ingest a folded item: that is the whole "no duplicate display"
guarantee. Rows are never purged (≈ 10k/year for Incident Monitor, ~100 bytes each).
Only items fetched after the feed is switched on are staged, so history is untouched
and no enable-time bookkeeping is needed. Switching the feed off sends later items back
to `articles`; unfolded staged items are folded at the next cycle regardless.

**Windows.** Fixed, aligned to JST: with a 6-hour interval the windows are
00–06, 06–12, 12–18, 18–24. An item belongs to the window containing its `fetched_at`
(not `published_at`: Incident Monitor stamps every item of a day with the same midnight
`published_at`, which would pile a whole day into one window). Only *closed* windows
(window end ≤ now) are digested; an empty window creates nothing.

**Digest creation** (new `app/services/feed_digest.py`, `build_digests(session, now)`,
called from `fetch_all_feeds()` after the fetch step and before `cleanup_old_articles`,
wrapped so a failure never fails the fetch cycle — same pattern as the genre-split
refresh). For each digest feed and each closed window with unfolded items, in one
transaction: insert one `Article` on that feed and set `digest_article_id` on those
items. The article:

- `guid = "digest:<feed_id>:<window_start UTC ISO>"`; when that guid already exists (a
  straggler committed after its window was digested) append `:2`, `:3`, … — a digest is
  never edited after creation.
- `url` = the feed's `site_url`, else the feed URL. `title` = "<feed title>
  （<M/D> HH:00–HH:00・N件）" in JST. `published_at` = window end (UTC ISO).
- `content` = HTML `<ul>` of `<li><a href="url" target="_blank" rel="noopener
  noreferrer">title</a></li>`, ordered by `fetched_at` (both HTML-escaped).
  `summary` = the plain titles, one per line, so FTS finds them.
- LLM exclusion without touching the five phase queries: `extract_status = NULL` with
  `content` set (Phase 0 only takes `content IS NULL`), `ai_summary` pre-filled with a
  one-line "N 件のまとめ" (Phase 1 needs `ai_summary IS NULL`), `tag_suggestions = "[]"`
  (Phase 2 needs NULL), `chat_suggestions = "[]"` (Phase 3 needs NULL). Phase 4 only
  handles Saved articles; saving a digest legitimately gets a reference summary.

**Protections.** Saved articles are unaffected: pre-existing articles of the feed are
never touched, and staged items were never articles. Digest articles are ordinary
unsaved articles, so retention cleanup removes them once read and past the retention
period, like any other; their `digest_items` rows stay.

## Constraints

- Every UPDATE on `articles` re-runs the FTS triggers; the design inserts one article
  per window and never updates articles.
- Follow the lazy-import convention for cross-service calls in routers.
- No LLM calls anywhere in this feature; tests need no LLM mock.
- A window length that does not divide 24 is rejected (HTTP 422) at the API.

## Left to the builder

- Exact toggle icon/wording (Japanese preferred, matching the UI).
- Test layout under `backend/tests/` (suggested: `test_feed_digest.py`).
- Version: minor bump (v0.18.0), per the project's history for features.

## Revision (2026-11-30)

The approved design hid new items with `dismissed_at` and deleted them when folded,
with a tombstone table to stop re-ingest. Reading `background_processor.py` showed the
hidden items would still be extracted and summarised by the LLM, and every insert and
delete would re-index through the FTS triggers. Staging items outside `articles` gives
the same behaviour the owner approved (folded items vanish, never reappear, nothing to
delete by hand) without either cost, and merges "hidden originals" and "tombstones" into
one table.

## Revision 2 (2026-11-30, after the whole-branch review)

- Each digest article's `url` is derived from its (unique) `guid`:
  `<site_url or feed url>?digest=<quoted guid>` (`&` when the base already has a query).
  A per-window url was not enough: `:2` digests and digests of different feeds sharing a
  `site_url` collided in `normalized_url`, and dedup deleted one of them, leaving its
  entries marked folded but shown nowhere.
- `fetch_feed` skips a guid that already exists in the *other* table for that feed
  (articles when digest is on, `digest_items` when it is off). Without this, switching the
  mode re-staged items the owner had already read, or resurrected folded items as new
  unread articles, which broke "a folded item is never shown again".
- `POST /articles/{id}/extract` returns 409 for a digest article (guid prefix `digest:`)
  and the reader hides the button: re-extracting replaced the list with the site's front
  page.

## Revision 3 (2026-11-30, found on production after v0.18.0)

Digest items bypass `dedup_articles`. JP Incident Monitor lists 1,729 entries but only
1,579 distinct URLs (98 URLs shared by several guids); before digest mode dedup deleted
the extras every cycle. On the first fetch after enabling, 157 items were staged and 148
of them already existed as articles, so the first digest would have been a wall of old
duplicates. `build_digests` now applies the dedup rule itself: an item whose normalized
URL already exists as an article, was listed in an earlier digest of that feed, or repeats
within the window is marked `digest_article_id = 0` (duplicate, not shown) and not listed;
a window with only duplicates creates no digest. Trade-off (same as dedup's): a genuinely
new update published on an already-seen URL is not listed.
