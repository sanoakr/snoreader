# SnoReader

[日本語版 README](README.ja.md)

A self-hosted RSS reader — access from multiple devices on your LAN via browser.

## Features

- RSS / Atom feed subscription with automatic refresh (60-minute interval, parallel fetching)
- 3-pane layout on desktop, single-pane reader on mobile (drag right from the left edge: back to the list, swipe left: next article; floating prev/next buttons)
- Mark articles read / unread (toggle) or saved
- Full-text search via SQLite FTS5, results sorted newest first
- Article content extraction in reader mode (trafilatura, charset-aware for Shift_JIS / EUC-JP sites)
- Stable reader layout — extraction fills in every body image's `width`/`height` (from the page's own markup, falling back to reading the dimensions out of the image header over a ranged request — only for public hosts on ports 80/443, with redirects not followed, since an `<img src>` in fetched page content is attacker-controlled and must not be able to aim requests at loopback or LAN addresses), so the browser reserves the space before the image arrives and the reading position never shifts mid-article. Large GIFs (≥ ~200×200) are not auto-loaded: a placeholder box of exactly the image's own size waits for a tap, which keeps continuous GIF decoding — a cause of full-screen repaint flicker on iOS — off the page. Icon-sized GIFs load normally, and 1×1 beacons / lazy-load spacers (Togetter and Posfie emit dozens per page) are dropped outright once their size is known (a lazy-load tag's declared size belongs to the real image in `data-*`, so it is never applied to the shared placeholder `src`)
- Bilingual tagging — English/Japanese display toggle, manual input with auto-translation
- AI summary auto-generation (background job, Japanese bullet points)
- AI tag suggestions — existing-tag keyword match (title / body, Unicode-safe) merged with LLM candidates
- Keyword auto-tagging is an explicit action, never a side effect of saving. Starring an article attaches nothing on its own — the same keyword matches show up as blue "Suggested:" chips in the reader, one tap each. The タグ ⚙ modal's `Saved に既存タグ付け` runs the match over Saved articles in bulk: untagged ones get up to 3 tags, and articles with 4 or more have their tags stripped and rebuilt. Its neighbour `Saved に AI タグ付け` is the LLM path (10 tag-less Saved articles per click, new tag names allowed) and `タグの日本語名を補完` fills in Japanese names. Each label names its object, since both tagging actions touch Saved articles only and the difference between them is `既存` vs `AI`. Each button carries the number of items it would touch (`対象 24 記事` / `未翻訳 5 タグ`, from `GET /tags/bulk-status`) and is disabled at zero — the old `Auto tag` / `AI tag` labels said neither what they did nor whether there was anything left to do, and with tags already attached to 1,857 of 1,881 saved articles the answer is usually "almost nothing"
- Article-scoped LLM chat panel that answers from the article, DuckDuckGo web search (a toggle, ON by default, forces a search on every message), and general knowledge
- Per-feed digest mode (📰 on a feed row) — folds each closed 6-hour window of a high-volume feed into one article of linked titles, and never shows a folded item twice
- Suggested chat questions — tappable chips of short, article-specific questions above the chat input. Pre-generated in the background (unread articles first) and cached per article, so the chips are already there when the article is opened. Sending a chip refreshes the chips into conversation-aware follow-ups; typing your own question leaves them as they are
- IDF-weighted "Recommend" view with automatic exclusion of high-coverage tags (present on over 20% of saved articles — such a tag says nothing about what you prefer). An article needs at least **two** surviving tags in common with your saved articles — a single chance overlap does not qualify it. The requirement is a tag count rather than a score floor because the score range grows with the size of the saved corpus, so any absolute floor stops discriminating as saved articles accumulate (sidebar order: All / Recommend / Saved)
- Genre triage for the unread backlog — every article is assigned exactly one genre by a deterministic tag→genre dictionary (no LLM, so a genre is a complete set you can act on in bulk). The sidebar lists genres with unread counts; picking one lists that genre's headlines, where you check rows and mark them read in one go (the old whole-genre **まとめて非表示** button was removed in v0.27.1; already-hidden articles can still be restored from the Dismissed view)
- Subgenres — a genre can hold one level of children. When a parent's unread count goes over 30, the sidebar expands its children so no single bucket looks too big to clear; below the threshold it stays a single row (and stays expanded while you are reading inside that parent, so the row you picked does not vanish under you). A tag rule points at whichever level owns it, and resolution prefers the more specific one, so moving a genre's dominant tag down to a child actually splits the bucket. Selecting a parent covers its children too; the synthetic "その他" row selects only what is classified directly on the parent. A bucket still over 30 gets an amber badge, since a skewed tag distribution cannot always be split by meaning. `ジャンル管理` has a `推奨サブジャンルを投入` button that installs a measured default split for AI・LLM and 開発・技術 (idempotent; re-running it only adds what is missing)
- Automatic split suggestions — when a genre's unread count goes over 50 (`SNOREADER_GENRE_UNREAD_LIMIT`), the hourly fetch computes proposals for subdividing it and `ジャンル管理` shows them with a count badge. Three approaches are tried: demote a catch-all tag so more specific genres win it back, split a genre's own tags into new siblings, or adopt a frequently co-occurring tag that has no rule yet. Every number shown is measured by re-classifying the actual unread set against the proposed dictionary, never estimated — a proposal reports both what the over-limit genre itself drops to and what the worst affected genre becomes. Proposals are **never applied automatically**: you review each one, edit the suggested Japanese label, and apply it with one click (which rewrites the dictionary and reclassifies existing articles, so it takes around a minute). Dismissing one stops it coming back until that genre grows further; applying one clears the rest, since a dictionary change invalidates their numbers. The unclassified その他 bucket gets proposals too: any measured improvement qualifies there, even if it stays over the limit. Deleting a genre lists the tag rules that will be lost with it, because articles with no other clue fall into その他
- Headline scan view — the plain list views (All / Unread / Read, a feed, a genre, a tag) are always one continuous headline list, one row per article (title, feed, age; long titles wrap), grouped by genre in sidebar order. Under each title is a **gist line**: one LLM-written line (about 40 characters) saying what the title does not (what is new, who it concerns), so you can decide whether to open the article without opening it; until it is generated the first line of the article's summary is shown in italics, and tapping the line expands the full summary. A background "Phase 5" writes the gists (unread, summarized articles only, newest first, one call per article, on the bulk lane) and, in the same call, assigns the article to a **story** — the same event or matter, including follow-ups and other outlets' reports — chosen from the recent stories (±72 h) of the same top-level genre. Stories are stored, never re-grouped later, and never collapsed: a story with two or more unread members is shown as a `■ story name (N)` header with every member's row (title + gist) indented under it, and a `この件を既読にする` button that checks all of its unread members (press again to uncheck them). Each row has a ★ on its left edge and a checkbox on its right edge meaning "mark this read" (remembered for the session); nothing is marked read until you press the button pinned to the **bottom of the list** (always visible while scrolling), `✓ 印のある N 件を既読にする`, which marks only the checked unread rows read (they disappear from the list together with any rows that were already read; the undo brings back only the ones just marked) and leaves the rest unread, with a one-level undo in the status bar. The title size is adjustable per device with the `A−` / `A+` buttons in the status bar (13–28 px, default 19, stored in `localStorage`; the gist line follows 3 px smaller). The article body has its own `A−` / `A+` in the reader header (12–30 px, default 16, per device in `localStorage`). The toolbar's `すべてチェック` / `すべて外す` buttons check / uncheck every unread row of the current list at once (the old toolbar `Mark all read` / `まとめて既読` are gone from the headline list; the card views keep them). The list respects the sidebar scope (a feed or a genre shows only its own rows). On a PC the headline list is the left pane and the reader the right pane, like the card list; Recommend, Saved, Dismissed, extract-failed and search have no headline version and keep the card list. `Space` / `Shift+Space` scroll the list a screen down / up. Opening a row still reads it in the reader as before
- Hidden (dismissed) articles — hiding never marks an article read, so hidden articles stay out of the retention-based auto-delete and can be restored from the "非表示にした記事" view or from search, where they carry a 非表示 badge
- Editable genre dictionary — add/remove genres, rename them, reorder priority (which genre wins when an article's tags hit several), and move tags between genres in the ジャンル管理 modal, opened from the sidebar's ジャンル ⚙ (a centered overlay — the dictionary editor does not fit the 256px sidebar; ✕, Escape or a backdrop click closes it, and the list shortcuts are suspended while it is open). Every change reclassifies existing articles immediately and reports how many moved; unclassified articles are reachable as the "その他" genre so the dictionary can be grown from real data
- Saved view with per-tag filter chips plus an "Untagged" chip
- Related saved articles at the bottom of the reader — 3 random Saved articles that share at least one tag (or AI tag suggestion when the current article has no manual tags); clicking one loads it into the right pane
- Extract-failure management UI — articles whose body fetch failed are classified (404 / 403 / transient error / user-skipped) and surfaced in a sidebar modal with per-article **retry / summary-only / delete** actions, plus bulk ops. Transient errors auto-retry after a 5-minute backoff; permanent failures stop blocking LLM summarization so Phase 1 falls back to the RSS summary
- OPML import / export
- Saved articles import (Inoreader / Google Reader JSON format)
- Cross-feed duplicate cleanup — matches articles by normalized URL (tracking params/fragment stripped), keeping saved > non-Hatena-Bookmark > oldest fetched, and merges read/saved state and tags from the removed copy. Runs automatically after each scheduled fetch, plus an on-demand "重複記事を整理" button behind the sidebar's フィード ⚙ with a dry-run preview
- Same-story clustering — when two feeds cover the same news within 12 hours, keeps one representative (saved > non-Hatena-Bookmark > longer title > earlier publish) and dismisses the rest. Title similarity alone cannot separate a restated headline from a different blogger's post on the same topic, so UGC hosts (Zenn, Qiita, GitHub, note, hatenablog, …) are excluded from clustering. Dismissed, not deleted — the losing copy stays visible in the Dismissed view
- Quote-feed suppression — articles from sites you already subscribe to directly (derived from what each feed actually serves, so a new feed is picked up automatically) are skipped when ingesting Hatena Bookmark. Off via `SNOREADER_SKIP_SUBSCRIBED_HOSTS_IN_QUOTE_FEEDS=false`; the covered hosts are listed under the sidebar's フィード ⚙
- Sidebar management sits next to what it manages — each section heading (タグ / ジャンル / フィード) carries a ⚙ for its own tools only. タグ and ジャンル open a centered modal (tag rename and bulk tagging / the genre dictionary and split suggestions), since neither fits a 256px column; フィード unfolds a single row in place (duplicate cleanup, exclude patterns, OPML import/export). Saved-article JSON import/export sits directly under ★ Saved, and `+ Add Feed` is the last row of the feed list
- Keyboard shortcuts (`j`/`k` navigation, `s` save, `/` search)
- Mobile top bar shows the current category, view total, and overall unread count
- Dark mode support

## Tech Stack

| Layer | Technology |
|-------|-----------|
| Backend | Python 3.12, FastAPI, SQLAlchemy (async) |
| Frontend | React 19, Vite, TypeScript, Tailwind CSS v4, TanStack Query |
| Database | SQLite (WAL mode) + FTS5 full-text search |
| Feed parsing | feedparser, trafilatura |
| Scheduler | APScheduler 3.x |
| AI (optional) | mlx-lm.server (local LLM, OpenAI-compatible) |
| Web search (optional) | DuckDuckGo via `ddgs` |

## Prerequisites

- Python 3.12+
- Node.js 20+

## Setup

```bash
# Backend
cd backend
uv sync          # or: python3 -m venv .venv && source .venv/bin/activate && pip install -e .

# Frontend
cd frontend
npm install
```

## Development

```bash
make dev          # starts backend (:8000) + frontend (Vite) concurrently
```

Open http://localhost:5173. Vite proxies `/api` requests to the backend.

## AI Features (optional)

AI summary and tag suggestion require a local LLM server.

```bash
# Start the LLM server (separate terminal)
mlx_lm.server --model prism-ml/Ternary-Bonsai-8B-mlx-2bit --port 8880
```

| Environment variable | Default | Description |
|---|---|---|
| `SNOREADER_LLM_BASE_URL` | `http://localhost:8880/v1` | LLM API base URL |
| `SNOREADER_LLM_MODEL` | `default` | Model name |
| `SNOREADER_LLM_TIMEOUT` | `120` | Request timeout (seconds) |
| `SNOREADER_LLM_REASONING_EFFORT` | `none` | Reasoning (thinking) effort. `none` disables thinking, which makes summarization 4-5x faster at no quality cost. Set to an empty string for servers that do not accept the parameter. Note that `none` also turns off the server's thinking *parser*, so a model that thinks anyway leaks its reasoning into the reply body — SnoReader strips that in `llm_client` (see below). |
| `SNOREADER_SUMMARIZE_INTERVAL_SECONDS` | `180` | Background summarization interval |
| `SNOREADER_SUMMARIZE_BATCH_SIZE` | `5` | Articles per summarization batch |

When the LLM server is available, SnoReader:
- Auto-generates Japanese bullet-point summaries for articles (background job, priority: Saved > Unread > Read)
- Feeds the model the article body as plain text (HTML stripped) up to 12,000 characters; longer articles keep their head and tail so the conclusion is not cut off
- Suggests tags based on the AI summary
- Auto-translates manually entered Japanese tags into English
- Enables a chat panel at the bottom of the reader pane for free-form questions about the current article (session-only history, cleared on article switch)

### Reference summaries for kioku

For each **Saved** article, a background loop (Phase 4, `reserved` lane) generates a separate `reference_summary` — a 600–1,000 character summary written for *retrieval* rather than reading (one-to-two-sentence gist, 5–10 facts with names / versions / numbers / dates kept verbatim, who-claims-what, and the as-of date). It never replaces `ai_summary`.

- Newest-saved first, so it is usable while the backlog is still being worked through. An article is regenerated only when the **prompt version** (`…/ref-vN`) is older, or when an excerpt-based summary can be redone from a newly extracted body — a model-name change alone does not trigger regeneration.
- `GET /api/export/saved-articles` adds `reference_summary`, `reference_summary_at`, `reference_summary_version`, `reference_basis` (`content` = from the extracted body, `excerpt` = from the feed excerpt, so lower confidence) and `genre`. Articles without one yet return those four as `null`.

### Thinking-block stripping

`llm_client.chat_completion` drops a thinking block the server left in the reply body before returning it, and returns nothing when the reply was cut off mid-thinking.

This is needed because `SNOREADER_LLM_REASONING_EFFORT=none` tells Ollama not to *parse* thinking, not merely not to request it. When the model thinks anyway — measured at 11 of 24 replies for `qwen3.8:27b-mlx` on a long article with chat history — the reasoning text and its closing `</think>` land in the message body. The opening tag is injected by the chat template rather than generated, so the shape is `<draft>…</think><answer>` with no `<think>` at all, which is why the split is on the closing tag. Summaries and tags never showed this because `finalize_bullets` and the tag regex discard anything unstructured; chat and question suggestions pass the text straight through.

### Runaway repetition

The model occasionally answers correctly and then repeats itself verbatim until it exhausts `max_tokens` (observed at 10001 characters with `finish_reason: "length"`), in two shapes: a single sentence repeating, and a two-paragraph A/B/A/B cycle. Two guards:

- The chat endpoint sends `frequency_penalty` (0.5). It is passed per call rather than set globally, because summaries repeat `・` and tag output repeats `|` and `,` by design — penalising repeated tokens everywhere would damage those structured formats.
- `llm_client` cuts a repeating cycle back to one occurrence before returning. The loop always runs to the end of the message (that is what exhausts the budget), so the repetition is always a suffix and cutting it is safe. Blank lines are ignored when matching, since the observed loops put one between each repeat.

The penalty makes the loop rarer; the cut makes it invisible when it still happens.

### Suggested chat questions

Above the chat input, SnoReader shows up to 4 short question chips tailored to the current article; clicking one sends it as the next message.

Suggestions are cached in `articles.chat_suggestions` and served by `GET /api/articles/{id}/chat-suggestions`. That endpoint never calls the LLM by default — opening an article only reads the cache. The cache is filled ahead of time by the background processor's **Phase 3**, which walks every summarized article and generates its chips, so in normal use the chips are simply there when the panel opens. Phase 3 runs on the `bulk` lane at `PRIORITY_IDLE`, the lowest priority in the queue, so summary and tag generation (`PRIORITY_BACKGROUND`) always drains first and foreground requests on the `reserved` lane are untouched. Its order is unread → saved → newest, because chat is opened on articles you have not read yet. The sidebar's AI status line shows the remaining count as `質問候補 N件`.

When nothing is cached yet — a brand-new article, or one where the model returned nothing usable — the panel falls back to a **✨ 質問候補を生成** button, and that click issues the request with `?generate=true`. Generation takes roughly 8 seconds against a warm local model and is stored, so the chips are instant on every later visit.

The chips stay visible for the whole conversation. Sending one calls `POST /api/articles/{id}/chat-suggestions` with the conversation so far and replaces the chips with follow-ups that build on the answer instead of repeating it; the old chips stay on screen with a small spinner until the new ones arrive. Typing your own question does **not** trigger that call — the current chips simply remain. Follow-ups are never written to `chat_suggestions`, so one reader's chat session can't change the opening questions the next visit shows.

### Chat web search

The article is the chat's primary context, but the assistant may also answer from web search results and its own general knowledge, marking anything that comes from outside the article as such.

A DuckDuckGo search via `ddgs` runs when the message contains an explicit search instruction (`検索`, `調べて`, `search`), a recency keyword (`最新`, `latest`, or a "今…？" question), or an explanation request (`とは`, `意味`, `背景`, `経緯`, `違い`, `なぜ`, `理由`, `what is`, `why`, `explain`, …). Requests that only restate the article (`要約`, `まとめて`, `結論`) skip the search to avoid the added latency, unless an explicit search instruction is also present. The top 3 results are injected into the LLM context and their source links are returned alongside the reply. Search failures or timeouts fall back silently to article-and-knowledge answers.

News questions usually have no answer in the article or in the model's training data, so a keyword heuristic can miss them. The chat input therefore has a **🔍 Web search ON/OFF** switch, **ON by default** and remembered in `localStorage`. While ON, the client sends `force_web_search: true` and the backend searches on every message regardless of the trigger words (the query is written by a small LLM call, `ai/search_query.py`, from the article title, the last few chat turns and the message, so pronoun-only questions like "since when?" become a self-contained keyword query. If that call fails or returns nothing, the query falls back to `<title> <message>`; the non-forced path keeps using the message alone and makes no extra LLM call), and the prompt tells the model to treat the results as the primary evidence beyond the article rather than as a supplement. While OFF, the heuristic above applies as before. If a forced search returns nothing, the reply is still generated from the article and general knowledge and no sources are shown.

### Feed digest

High-volume feeds (an incident monitor, a security-advisory list) bury everything else when read one item at a time. A feed can be switched to **digest mode** with the 📰 button on its row in the sidebar (off by default; ON means every 6 hours, stored as `feeds.digest_interval_hours`, settable via `PUT /api/feeds/{id}` to 1, 2, 3, 4, 6, 8, 12 or 24).

In digest mode a feed's new entries are not created as articles. They are staged in `digest_items`, and at the end of each fetch cycle `feed_digest.build_digests()` folds every **closed** window into **one article** whose body is a list of linked titles (`<feed> (11/30 06:00–12:00・12件)`). Windows are aligned to JST midnight (6 h → 00–06, 06–12, 12–18, 18–24) and an entry belongs to the window containing its **fetch** time, not its `published_at` (some feeds stamp a whole day with one midnight date, which would pile everything into one window). Empty windows create nothing, and a digest is never edited afterwards: an entry that arrives late for an already-digested window goes into a second digest for it.

A folded entry never comes back. The `(feed_id, guid)` row stays in `digest_items` after folding, so the next hourly fetch skips it instead of re-ingesting it. Digest items skip the normal dedup pass, so the fold step applies the same rule itself: an entry whose normalized URL already exists as an article, was already listed in an earlier digest of that feed, or repeats inside the window is not listed again (some feeds re-publish one URL under several guids). Only entries fetched after the switch is turned on are staged; existing articles are untouched, and entries can no longer be saved individually (save the digest instead). Digest articles are created pre-filled (`ai_summary`, `tag_suggestions`, `chat_suggestions`) so none of the background LLM phases process them, and entry URLs that are not `http(s)` are shown as plain text rather than links. Zero Wire is intentionally not digested: it publishes about 13 items a month, so a window would hold 0–2.

## Production

```bash
make prod   # build frontend + start backend on port 8000
```

## Keyboard Shortcuts

| Key | Action |
|-----|--------|
| `j` / `Arrow Down` | Next article |
| `k` / `Arrow Up` | Previous article |
| `s` | Toggle save |
| `o` / `Enter` | Open original article in browser |
| `/` | Focus search |
| `r` | Refetch articles and feeds |
| `Space` | Headline view: scroll the list one screen down (in card view it scrolls the reader) |
| `Shift+Space` | Headline view: scroll the list one screen up |

## Migrating from Inoreader

You can import your Inoreader Saved (starred) articles into SnoReader.

1. In Inoreader, go to **Preferences > Data management > Export**
2. Download the exported JSON (`starred.json`)
3. In the SnoReader sidebar, click **Import Saved** (right under ★ Saved) and upload the file

Supported formats:
- Inoreader / Google Reader format: `{"items": [...]}`
- Plain JSON array: `[{"url": "...", "title": "...", ...}]`

## Project Structure

```
snoreader/
├── backend/
│   └── app/
│       ├── main.py               # FastAPI app + lifespan
│       ├── models.py             # SQLAlchemy ORM models
│       ├── schemas.py            # Pydantic request/response schemas
│       ├── config.py             # Settings (env: SNOREADER_*)
│       ├── database.py           # SQLite async engine
│       ├── routers/
│       │   ├── feeds.py          #   feed CRUD
│       │   ├── articles.py       #   article list/detail/AI/search
│       │   ├── tags.py           #   tag CRUD + article tagging
│       │   ├── opml.py           #   OPML import/export
│       │   └── imports.py        #   Inoreader/article import
│       ├── services/
│       │   ├── feed_fetcher.py   #   RSS fetch + parse
│       │   ├── feed_digest.py    #   fold digest-feed windows into one article
│       │   ├── content_extractor.py # trafilatura article extraction
│       │   ├── scheduler.py      #   APScheduler: feed refresh + AI summarization
│       │   └── web_search.py     #   DuckDuckGo search helper for chat
│       └── ai/
│           ├── llm_client.py     #   OpenAI-compatible LLM client
│           ├── summarizer.py     #   article summarization
│           ├── reference_summarizer.py #   reference summaries for kioku (Saved only)
│           ├── question_suggester.py # chat question suggestions
│           ├── search_query.py   # chat web-search query generation
│           └── tagger.py         #   bilingual tag suggestion
├── frontend/
│   └── src/
│       ├── App.tsx
│       ├── api/client.ts         # API client functions
│       ├── types/index.ts        # TypeScript interfaces
│       ├── hooks/                # TanStack Query hooks
│       └── components/
│           ├── layout/FeedSidebar.tsx
│           └── articles/{ArticleList,ArticleCard,ArticleReader,ArticleChatPanel}.tsx
├── data/                         # SQLite DB (gitignored)
├── certs/                        # TLS certificates (gitignored)
└── Makefile
```

## License

[MIT](LICENSE)
