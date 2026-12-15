import type { GenreCount, Headline } from '../../types';

/** 1 行の見出し、または同じ話題の束（束は畳まず、全員の行を並べて出す） */
export type HeadlineEntry =
  | { kind: 'row'; item: Headline }
  | { kind: 'story'; storyId: number; label: string; items: Headline[] };

export interface HeadlineGroup {
  key: string;
  label: string;
  entries: HeadlineEntry[];
  /** グループ内の未読の見出し数と全件数（束の中身も数える） */
  unread: number;
  total: number;
}

// どのジャンルにも入らない行（ジャンル未設定・未読の保存記事など）をまとめる末尾のグループ
const OTHER_KEY = 'other';
const OTHER_LABEL = 'その他';
// スナップショットに 2 件以上いる話題だけを束にする（1 件だけなら普通の行）
const MIN_STORY_MEMBERS = 2;

/** 束の中身も含めて、表示順に平らにした見出し（j/k の移動順） */
export function flattenEntries(groups: HeadlineGroup[]): Headline[] {
  return groups.flatMap(g => g.entries.flatMap(e => (e.kind === 'row' ? [e.item] : e.items)));
}

/**
 * 見出しをジャンル別にまとめ、同じ話題（story_id）の記事を束にする。
 * ジャンルの並びはサイドバー（GET /articles/genres）と同じで、親ごとに「子を順に → 親自身
 * （直下の記事がある場合か、子が無い場合）」。サイドバーに出ないジャンルは末尾の「その他」へ寄せる。
 * 束は一番新しいメンバーのグループの、そのメンバーの位置に 1 つだけ置く（別ジャンルのメンバーも
 * 引き寄せる。見えなくなる記事は無い）。束の中は受け取った順（API が公開日時の新しい順）のまま。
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

  const membersByStory = new Map<number, Headline[]>();
  for (const item of items) {
    if (item.story_id == null) continue;
    const members = membersByStory.get(item.story_id);
    if (members) members.push(item);
    else membersByStory.set(item.story_id, [item]);
  }

  const byKey = new Map<string, HeadlineEntry[]>(order.map(o => [o.key, []]));
  const rest: HeadlineEntry[] = [];
  const placedStories = new Set<number>();
  for (const item of items) {
    let entry: HeadlineEntry = { kind: 'row', item };
    const members = item.story_id != null ? membersByStory.get(item.story_id) : undefined;
    if (item.story_id != null && members && members.length >= MIN_STORY_MEMBERS) {
      if (placedStories.has(item.story_id)) continue;
      placedStories.add(item.story_id);
      entry = { kind: 'story', storyId: item.story_id, label: item.story_label ?? item.title, items: members };
    }
    const bucket = item.genre != null ? byKey.get(item.genre) : undefined;
    (bucket ?? rest).push(entry);
  }

  const toGroup = (key: string, label: string, entries: HeadlineEntry[]): HeadlineGroup => {
    const headlines = entries.flatMap(e => (e.kind === 'row' ? [e.item] : e.items));
    return { key, label, entries, unread: headlines.filter(h => !h.is_read).length, total: headlines.length };
  };
  const groups = order
    .map(o => toGroup(o.key, o.label, byKey.get(o.key) ?? []))
    .filter(g => g.entries.length > 0);
  if (rest.length > 0) groups.push(toGroup(OTHER_KEY, OTHER_LABEL, rest));
  return groups;
}
