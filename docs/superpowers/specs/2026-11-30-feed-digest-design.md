# Feed digest — design

Date: 2026-11-30. Status: approved by the owner in conversation (short design).

## Intent

Some feeds publish many small items (JP Incident Monitor 10–47/day, IT連携マップ
セキュリティ情報 3–9/day). Read one by one they bury everything else. For feeds the
owner designates, fold each time window's articles into **one article** whose body is a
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
- Anti-goal: the same item reappearing after the next hourly fetch (see Tombstones).

## Approaches considered

1. **Materialised digest article (chosen).** The fetch cycle creates a normal `Article`
   row. Read/unread, save, search (FTS) and the list/reader UI all work unchanged.
2. Digest computed at read time as a virtual list item. Rejected: it has no row, so it
   cannot be marked read, saved, found by search, or counted as unread.
3. LLM-written digest summaries. Rejected: not requested, and it spends local-LLM queue
   time on a list that needs none.

## Design

**Setting.** `feeds.digest_interval_hours INTEGER NULL` (NULL = off; enabling defaults
it to 6). Added by the manual `ALTER TABLE` migration in `main.py` lifespan. `feeds`
also records `digest_enabled_at` (ISO string) so only articles fetched after enabling
are ever digested. Set via the existing feed PATCH endpoint plus a toggle in the feed's
⚙ tools in the sidebar.

**Windows.** Fixed, aligned to JST: with a 6-hour interval the windows are
00–06, 06–12, 12–18, 18–24. Only *closed* windows are digested. An empty window creates
nothing. The window is chosen by the article's `published_at`, falling back to
`fetched_at` when the feed gives no date (same fallback as `article_cleanup`).

**Hide at ingest.** For a digest-enabled feed, `fetch_feed` inserts new articles with
`dismissed_at` set, so every existing list query (which filters `dismissed_at IS NULL`)
already hides them. This is what guarantees no duplicate display; items wait at most one
window.

**Digest creation** (new `app/services/feed_digest.py`, called from `fetch_all_feeds()`
after dedup/cluster and before `cleanup_old_articles`, wrapped so a failure never fails
the fetch cycle, like the genre-split refresh). For each enabled feed and each closed
window that has pending items:

- pending = articles of that feed, in the window, `fetched_at >= digest_enabled_at`,
  not saved, still carrying the ingest-time `dismissed_at`.
- Insert one `Article` on the same feed: `guid = "digest:<feed_id>:<window_start>"`
  (so re-running is idempotent via the existing `(feed_id, guid)` unique constraint),
  `url` = the feed's `site_url` (or feed URL), `title` = "<feed title> (<date> HH:00–HH:00 · N件)",
  `published_at` = window end, `content` = HTML `<ul>` of `<li><a href>title</a></li>`
  ordered by published time, `summary` = plain-text titles (so FTS finds them),
  `extract_status = "skipped"` so Phase 0 does not try to fetch it. Digest articles are
  excluded from LLM summary/tag/reference phases by the same marker.
- In the same transaction, write tombstones and delete the pending originals.
- If a window gets a late straggler after its digest exists, it goes into a new digest
  for that window with `guid` suffix `:2`, never edits the old one.

**Tombstones.** Deleting an original would let the next hourly fetch re-insert it (the
feed still lists it; the `ON CONFLICT DO NOTHING` key is gone). New table
`digested_items(feed_id, guid, digest_article_id, created_at)`, primary key
`(feed_id, guid)`. `fetch_feed` skips any entry whose `(feed_id, guid)` is a tombstone.
Rows are never purged (≈ 10k/year for Incident Monitor; far smaller than the cost of a
resurrected item). Deleting the digest article leaves its tombstones in place on
purpose: "folded once" is final.

**Protections.** Saved articles are never folded or deleted; they stay as individual
articles (un-dismissed at digest time if they were hidden at ingest). Digest articles are
ordinary unsaved articles, so retention cleanup removes them after the retention period
once read, like any other.

## Constraints

- Every UPDATE on `articles` re-runs the FTS triggers: update/delete per window in one
  batch, touch only affected rows.
- Follow the lazy-import convention for cross-service calls in routers.
- LLM calls: none. Tests need no LLM mock.

## Left to the builder

- Exact UI wording and where the toggle sits in the feed ⚙ panel.
- Whether the PATCH accepts `digest_interval_hours` alone or a nested object.
- Digest title wording in English vs Japanese (Japanese preferred, matching the UI).
- Test layout under `backend/tests/` (suggested: `test_feed_digest.py`).
- Version: minor bump (v0.18.0), per the project's history for features.
