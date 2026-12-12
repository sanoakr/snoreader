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
