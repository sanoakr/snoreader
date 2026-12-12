# Headline scan view — design

Date: 2026-12-13 · Status: approved approach (A), design pending approval

## Intent

Unread backlog sits at ~500 (509 on 2026-12-13). It is not old debt: 499 of 509 are under a
week old. Inflow is ~300 articles/day and the owner marks ~270/day read, so the reading
keeps pace but never catches up. Saved rate is ~0.7% (2/day), so almost all reading time is
spent glancing at articles that are not kept.

The owner's goal, in their words: grasp the overall flow even from headlines alone; be
satisfied when **every title has been checked** and nothing worth opening was missed.
So the target is "every headline seen, fast" — not "read less".

Root cause of the slowness: an article becomes read only when opened in the reader
(`ArticleReader.tsx` auto-mark effect). Checking a title costs one `j` + one reader render,
and a card (thumbnail + 2-line title + 2-line summary) is ~80px, ~10 per screen.

## Goals / non-goals / anti-goals

- Goal: scan all unread titles at 40–50 per screen and mark exactly what was seen as read.
- Goal: works on desktop and mobile.
- Non-goal (this iteration): any LLM judgement. LLM "要チェック" marks (approach B) are a
  possible follow-up once the scan view's effect is known.
- Anti-goal: anything that marks an article read whose title was not shown on screen
  (e.g. scroll-past auto-read — rejected by the owner because fast scrolling would mark
  unseen headlines). Anti-goal: hiding titles behind an LLM summary.

## Approaches considered

- **A. Headline scan view + page-forward read (chosen).** Dense one-line rows grouped by
  genre; a key/button marks the visible rows read and advances. No LLM.
- B. A + LLM "worth opening" flag per article from the saved-history signal. Deferred:
  adds an LLM call per article; better evaluated separately after A.
- C. LLM topic briefing (300 → tens of topic items). Rejected: titles end up behind a
  summary, conflicting with "check every title".

## Design (decided)

- **Toggle**: list toolbar gets `カード / 見出し`; choice persisted per device in
  `localStorage`. Card view is unchanged.
- **Row**: `title ─ feed_title · timeAgo`, one line, no summary, no thumbnail; save star
  kept. Clicking / Enter opens the reader as today (which marks it read as today).
- **Grouping**: by genre with a header `ジャンル名 (n)`, genres in the sidebar's order
  (`GET /articles/genres`: unread count desc), newest first within a genre. Articles with
  `genre` NULL/`other` go in an `その他` group at the end.
- **Mark read = page forward (owner's choice)**: `Space` or a bottom button
  `✓ ここまで既読にして次へ` marks only the rows currently visible in the list viewport read,
  then scrolls one screen. Rows the user scrolled past manually are *not* marked (that
  would mark unseen titles — the anti-goal); they stay bold so a gap is visible. Marked rows stay
  in the list dimmed for the session (snapshot, like `freezeList`) so the list does not
  reshuffle under the user.
- **Undo**: one level, restores the ids of the last page-forward to unread.
- **Backend**: a lightweight `POST /articles/mark-read` taking `{ids, is_read}` that runs a
  single `UPDATE … WHERE id IN (…)` touching only rows whose value changes (FTS triggers make
  every UPDATE re-index the row; never load `content`). Dismissed articles are excluded,
  consistent with `mark-all-read`.
- **Data**: grouping needs the whole unread set at once, not 50-row pages. Add a
  `GET /articles/headlines` returning only `id, title, feed_title, published_at, genre,
  is_saved, is_read` for the current filter (same filter semantics as `GET /articles`,
  default unread + not dismissed), unpaginated but capped (e.g. 2,000).
- Respects the current sidebar filter (feed / genre) — scanning one genre shows only it.

## Left to the builder

- Exact viewport detection (IntersectionObserver vs. geometry) and the scroll amount.
- Keyboard: `Space` in the list pane when the reader is not focused (`ArticleReader.tsx`
  already binds `Space` for pane scrolling — the two must not both fire); must honour the
  `document.body.dataset.modalOpen` guard like other list shortcuts. Existing `j/k/Enter`
  should move/open within the headline rows.
- Mobile: the button is sticky at the bottom; reader overlay behaviour unchanged.
- README (EN/JA) and CLAUDE.md shortcut sections must be updated if `Space` is added.
