# Headline gist lines and story bundles — design

Date: 2026-12-15 · Status: approach and open questions settled by the owner, design pending approval
Builds on: `2026-12-13-headline-scan-design.md` (headline scan view, v0.19.0–v0.22.0)

## Intent

The headline scan view (v0.19–v0.22) shows every unread title, but on its own it does not
make bulk reading easier. Unread articles are at **661** (2026-12-15). Inflow is about
300/day. The owner's diagnosis, in their words: **"タイトルでは中身が分からず、開くかどうか決められない"**.
Many titles do not say enough to decide whether to open the article. So each one costs
an open in the reader, or it gets skipped with some doubt.

Goal: put enough under each title to decide **open / not open** without opening the
article. Collapse the redundancy of the same story reported by several outlets, or
followed up over several days, so it is judged once.

Measured on the production DB (read-only, 2026-12-15):

- All 661 unread articles already have `ai_summary`. It averages 155 chars, which is 2–4 bullets.
  Showing full summaries would be about 46k chars/day of reading, which is too much. That is why the
  owner chose a **one-line LLM "gist"**, not the summary.
- Among the 40 newest unread `security` articles, the same story appears repeatedly:
  - Yodobashi leak: 3 articles (Yahoo, TechnoEdge, the official notice via Hatena).
  - The 3尉 death / 防衛相 response: 5 articles, each with a different new fact.
  - お名前.com / ConoHa outage: 2 articles, stop then resume.
  - SSL certificate revocation: 2 articles.

  The existing `story_clusterer` (title bigram Jaccard ≥ 0.45, cross-feed, UGC hosts excluded)
  dismissed only 1 article in the last 7 days. Titles from different outlets are worded too
  differently. Detecting "same story" needs the LLM.

## Goals / non-goals / anti-goals

- Goal: every unread headline row shows a **gist line**. The gist is ~40 Japanese chars,
  written by the LLM to say what the title does not: what is new, and who it concerns.
- Goal: articles about **the same story** are **bundled** under a story label inside their genre
  group. This includes identical reports, follow-ups, and different angles on one event.
- Goal: from a bundle you can mark the whole story read, and any row can be checked "後で読む"
  to keep it unread through the bulk read.
- Goal: the full `ai_summary` can be expanded on demand for a row whose gist was not enough.
- Non-goal: changing classification or genre. The genre is still the dictionary lookup.
- Non-goal: dismissing or deleting duplicates. `story_clusterer` and `deduplicator` are untouched.
- **Anti-goal (owner's decision): bundles are never collapsed.** Every article in a bundle
  keeps its own row with its own title and gist, indented under the story label. A wrong or
  over-eager bundle must never hide an article. The rejected alternative was folding to one
  representative row with "+N件".
- Anti-goal (carried over): nothing marks an article read whose row was not shown on screen.
- Anti-goal: a story bundle that reshuffles while the user is reading it.

## Approaches considered (owner chose a1)

What to show under the title:

1. First bullet of the existing `ai_summary`, with no LLM. Rejected as the main mechanism,
   because the first bullet often restates the title. It **is** kept as the display fallback
   while a gist is not generated yet.
2. **A new LLM-written gist line (chosen).**
3. LLM topic grouping inside a genre, with titles under the topic. Folded into (2) as the
   "story bundle" below, on the owner's condition that nothing is collapsed.

How "same story" is decided:

- **a1. Incremental assignment per article (chosen).** One LLM call per article returns its
  gist **and** which recent story it continues, or "new". The result is stored on the
  article, so a bundle never changes after assignment. The weakness is order dependence:
  a mis-assignment is not revisited later.
- a2. Re-cluster a genre's whole unread set in one LLM call on each fetch. Rejected: bundles
  reshuffle every cycle, one long call per genre, and one malformed output loses the whole
  genre's bundling.
- a3. Embedding similarity, then LLM confirmation. Rejected for now: it needs an embedding
  model on lethe as a new operational dependency.

## Design (decided)

### Data

- New table `stories`:
  - `id`
  - `genre`: the genre at creation
  - `label`: a short Japanese story name, written by the LLM when the story is created
  - `created_at`
  - `last_article_at`: the newest member's `published_at` or `fetched_at`, used for the candidate window
- New `articles` columns:
  - `gist` (Text, nullable)
  - `story_id` (Integer, nullable, FK `stories.id` `ON DELETE SET NULL`)
  - `gist_version` (String, nullable)

  Add them with the manual `ALTER TABLE` migrations in `main.py` lifespan, like the other columns.
- Article deletion (cleanup or dedup) leaves the story row. Deleting empty stories can be part of
  `article_cleanup` (builder's call).

### Background generation: Phase 5

- One loop, so concurrent calls never both create a "new" story for the same event.
- Target articles: `ai_summary IS NOT NULL AND gist IS NULL AND is_read = 0 AND dismissed_at IS NULL`.
  Order: `published_at DESC`.
  - Read articles are not processed: the feature exists only for scanning unread ones.
  - Backfilling the current 661 runs on its own.
- Lane `bulk`, `PRIORITY_BACKGROUND`. It shares capacity with Phase 1. Phase 1 must
  come first in practice, because Phase 5 needs `ai_summary` and `genre`. Since Phase 5
  only selects summarized articles, the ordering takes care of itself.
- Its own backoff dict, following the `_extract_skip_until` / `_reference_skip_until` convention,
  so a failure here never blocks Phase 1–4.
- One LLM call. The input is:
  - the title
  - the `ai_summary` bullets
  - **candidate stories**: stories with at least one member article whose *current* genre has the
    same **top-level genre** as this article (parent if the leaf has one, else itself), so events
    split across sibling sub-genres still bundle. Candidates are derived from members' current
    `Article.genre`, not from `stories.genre`, so `reclassify_all` never strands a story
    (`stories.genre` is informational only and is not maintained). The time window is **±72 h
    around this article's own `published_at`** (falling back to `fetched_at`), compared against
    the members' times, so the backfill of older articles bundles with stories of their own time.
    Newest first, capped at **30**. Each candidate gives its `id`, `label`, and up to 3 member
    titles. *(Builder-check calls, made by Claude.)*
- The output is JSON: `{"gist": str, "story": <candidate id> | "new", "label": str (when new)}`.
- Validation:
  - Strip `<think>…</think>` leaks (see the `reasoning_effort=none` leak note).
  - The gist must be non-empty, at most 60 chars, and not equal to the title.
  - A `story` id not among the candidates is treated as `"new"`.
  - If a new story has an empty `label`, the article title is the label.
- Failure handling:
  - If the gist fails validation, nothing is written and the article backs off.
  - If only the story part is malformed, the gist is written and `story_id` stays NULL. The article
    then shows as a normal, unbundled row.
- Writes: one UPDATE per article with `gist`, `story_id` and `gist_version` together, because of
  the FTS trigger cost. Also insert or update the `stories` row in the same transaction.
- The prompt asks the model to:
  - Bundle when the articles are about the **same concrete event or matter**, including
    follow-ups and other outlets.
  - Not bundle merely because the topic is similar. For example, two different companies'
    data leaks are two stories.
  - Write the gist to add what the title does not say, and never restate the title.
- `GIST_PROMPT_VERSION` works like `REFERENCE_PROMPT_VERSION`. Bumping it does **not**
  regenerate stored gists: bundles must not reshuffle. It only records which prompt wrote a row.

### API

- `GET /articles/headlines` adds `gist`, `ai_summary`, `story_id` and `story_label` to each item.
  `ai_summary` is needed for expand-on-demand. At about 155 chars × 2,000 rows maximum this is
  acceptable, and it still never reads `content`.
- The existing `POST /articles/mark-read` covers story-level read (pass the bundle's ids).
  No new write endpoint is needed for that.

### Display (headline view only, card view unchanged)

```
security (95)
■ 3尉死亡・防衛省の対応（5件）                        [この件を既読]
   ├ □ 防衛相「報道の内容なら対応違った」        ─ はてブ · 3h
   │     当初の報告では私的訓練の中身が大臣に伝わっていなかった
   ├ □ 竹刀は松本駐屯地から持ち込みか            ─ はてブ · 5h
   │     私的「訓練」の指導役と持ち込み経路が判明
   └ □ 特別防衛監察を実施へ                      ─ Yahoo · 8h
         …
□ ヨドバシ 顧客メアド1043万件流出               ─ Yahoo · 1d
     外部サービス連携システム経由、メールニュースは配信停止
```

- Each row shows the title, a meta line as today, and the **gist** on the second line in a lighter
  color. If `gist` is still NULL, the first `ai_summary` bullet is shown, visibly marked as a
  fallback (e.g. dimmer). If that is missing too, only the title is shown.
- Tapping a row's gist, or a small ▸, expands the full `ai_summary` inline. Clicking the title
  opens the reader as today.
- Articles with the same `story_id` where **2 or more** of them are in the snapshot are shown as
  a bundle: the story label with a count, then the members indented, newest first. The bundle sits
  in the genre group of its **newest member**, at that member's position, and pulls in members
  whose leaf genre differs (they are still shown, only in that group). Singletons are plain rows.
  *(Claude's call: keeps a story in one place instead of split across sibling genres.)*
- Grouping is computed from the frozen `useHeadlines` snapshot, like the genre grouping, so it
  does not move while the user reads.

### One continuous list and the final bulk read (owner's decision, replaces paging)

- The owner chose approach A as originally stated: **no pages**. The headline view becomes one
  continuous scrolled list of the snapshot. The v0.20–v0.22 paging is removed: fit-to-screen page
  sizing (`headlineFit`, the 60-row candidate render, the `ResizeObserver` re-measure), the
  `headlineStart`/`headlineHistory` stack, `pageGroups`/`（続き）`, page-forward/back on
  `Space`/`Shift+Space`. The PC top/bottom split with the draggable divider stays.
- The owner also wants the list **viewable per feed and per genre** as well as whole. This is the
  existing sidebar scoping (`feed_id` / `genre` on `GET /articles/headlines`). The bulk read below
  always applies to exactly what the current list shows. *(Claude's reading of "フィードごと、
  ジャンルごとでも表示できる"; confirm at review.)*
- **後で読む** is a per-row checkbox. A checked article simply **stays unread** (owner's
  decision): no new column, no new view. The checks live in client state for the snapshot,
  persisted to `sessionStorage` so a reload does not lose them, and are cleared when a new
  snapshot is taken.
- **"印のない記事をすべて既読"** is a button at the **end of the list**. It marks every unread row of
  the snapshot read except the checked ones, via `POST /articles/mark-read`. It is placed only at
  the end, so reaching it means having scrolled past every row. That is how the "never mark an
  unseen row read" anti-goal is kept without paging. The button shows the count it will mark.
  Undo (one level) replays the returned ids, as today.
- "この件を既読" on a story bundle marks all of that bundle's members, except the checked ones. With
  no pages, every member is on screen together.
- `Space`: with no pages, `Space` in the headline view scrolls the list by one screen. Shortcut
  tables in both READMEs and CLAUDE.md change accordingly.

## Left to the builder

- The exact prompt wording and the JSON parsing robustness.
- Whether empty stories are deleted, and where.
- Row styling details, the expand affordance, and mobile tap targets.
- Tests: Phase 5 with a mocked LLM, covering
  - a new story versus joining an existing one
  - an out-of-candidates id falls back to new
  - a gist failure means no write and a backoff
  - a story-only failure writes the gist with a NULL `story_id`
  - a dismissed or read article is skipped

  Also tests for the headline payload fields.
- README EN/JA, CLAUDE.md (Phase 5, the new table and columns), and the version bump per `AGENTS.md`.
