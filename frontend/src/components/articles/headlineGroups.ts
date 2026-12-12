import type { GenreCount, Headline } from '../../types';

export interface HeadlineGroup {
  key: string;
  label: string;
  items: Headline[];
}

// どのジャンルにも入らない行（ジャンル未設定・未読の保存記事など）をまとめる末尾のグループ
const OTHER_KEY = 'other';
const OTHER_LABEL = 'その他';

/**
 * 見出しをジャンル別にまとめる。並びはサイドバー（GET /articles/genres）と同じで、
 * 親ごとに「子を順に → 親自身（直下の記事がある場合か、子が無い場合）」。
 * サイドバーに出ないジャンル（件数集計から外れる保存済み記事など）は末尾の「その他」に寄せる。
 * 各グループ内は受け取った順（API が公開日時の新しい順で返す）を保つ。
 */
export function groupHeadlines(items: Headline[], genreTree: GenreCount[] | undefined): HeadlineGroup[] {
  const order: { key: string; label: string }[] = [];
  for (const node of genreTree ?? []) {
    if (node.genre === OTHER_KEY) continue;
    for (const child of node.children) order.push({ key: child.genre, label: child.label_ja });
    if (node.direct_count > 0 || node.children.length === 0) {
      order.push({ key: node.genre, label: node.label_ja });
    }
  }

  const byKey = new Map<string, Headline[]>(order.map(o => [o.key, []]));
  const rest: Headline[] = [];
  for (const item of items) {
    const bucket = item.genre != null ? byKey.get(item.genre) : undefined;
    if (bucket) bucket.push(item);
    else rest.push(item);
  }

  const groups: HeadlineGroup[] = order
    .map(o => ({ key: o.key, label: o.label, items: byKey.get(o.key) ?? [] }))
    .filter(g => g.items.length > 0);
  if (rest.length > 0) groups.push({ key: OTHER_KEY, label: OTHER_LABEL, items: rest });
  return groups;
}

/** 1 ページに表示するグループの断片。件数はページ内ではなくグループ全体のもの */
export interface HeadlinePageGroup extends HeadlineGroup {
  unread: number;
  total: number;
  // 前のページから続いているグループか（見出しに「続き」と出す）
  continued: boolean;
}

/**
 * グループ順に平らに並べた見出しのうち [start, start + size) を切り出し、
 * グループごとにまとめ直す。グループ見出しの件数はグループ全体で数える
 */
export function pageGroups(groups: HeadlineGroup[], start: number, size: number): HeadlinePageGroup[] {
  const end = start + size;
  const result: HeadlinePageGroup[] = [];
  let offset = 0;
  for (const g of groups) {
    const gStart = offset;
    const gEnd = offset + g.items.length;
    offset = gEnd;
    if (gEnd <= start || gStart >= end) continue;
    result.push({
      ...g,
      items: g.items.slice(Math.max(start - gStart, 0), Math.min(end, gEnd) - gStart),
      unread: g.items.filter(h => !h.is_read).length,
      total: g.items.length,
      continued: gStart < start,
    });
  }
  return result;
}
