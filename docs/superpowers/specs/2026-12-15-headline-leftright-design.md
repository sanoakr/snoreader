# Headline list as the standard list, left/right split — design

Date: 2026-12-15 · Status: approved by the owner ("この方向で進めてください")
Builds on: `2026-12-15-headline-gist-stories-design.md` (v0.23.0)

## Intent

With story bundles (v0.23.0) the owner can jump from a bundle to the individual articles, so the
per-article **card list** is no longer needed for the everyday list views. The owner's words:
the card view of articles one by one is unnecessary; headline view should be left/right split.

## Design (decided, as shown to and approved by the owner)

- For the **plain list views** (All / Unread / Read, a feed, a genre, a tag) the list is **always
  the headline list**. The `カード | 見出し` toggle and the `snoreader_list_mode` setting are removed.
- **Left/right split on PC** (`md:`): headline list on the left (fixed width 28rem, full window
  height), reader on the right (full height). The v0.20–v0.22 top/bottom split — its draggable
  divider, `snoreader_headline_split`, and `ArticleReader`'s `fillParent` — is removed.
- Mobile is unchanged: the list is full-screen, opening an article overlays it full-screen.
- Everything inside the headline list is unchanged: gist line per row (kept in the row — owner
  accepted proposal 2), story bundles, 後で読む checkboxes, the bulk button at the end of the list,
  status bar with undo, `Space`/`Shift+Space` scrolling the list.
- **Recommend / Saved / Dismissed / extract-failed / search keep the card list** (left/right as
  before). They have no headline version: the headline view needs the whole genre-grouped set.
  *(Claude's call, shown to the owner as proposal 1 and accepted.)*

## Anti-goals

- Do not change the backend, the headlines API, or any stored data.
- Do not change the card list's own behaviour (infinite scroll, pull-to-refresh, etc.).

## Plan (small change: tasks live here instead of a separate plan file)

1. `ArticleList.tsx`: always headline when `headlineAvailable`; delete `listMode`/toggle, split
   state, divider, `listPaneRef`; list pane `md:w-[28rem] md:h-screen md:border-r` for headline.
2. `ArticleReader.tsx`: delete the `fillParent` prop.
3. Verify: `npx tsc -b`, lint at the 24-problem baseline, browser check on a DB copy (PC left/right,
   mobile, Space, bundles/bulk still work, Recommend still shows cards).
4. README EN/JA + CLAUDE.md + version 0.24.0, review of the branch, then the AGENTS.md release flow.
