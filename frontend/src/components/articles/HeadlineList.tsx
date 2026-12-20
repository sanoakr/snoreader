import { memo, useCallback, useState } from 'react';
import { useUpdateArticle } from '../../hooks/useArticles';
import type { Headline } from '../../types';
import type { HeadlineGroup } from './headlineGroups';
import { timeAgo } from './timeAgo';

interface Props {
  groups: HeadlineGroup[];
  selectedId: number | null;
  onSelect: (id: number) => void;
  /** 「既読にする」の印を付けた記事の id（下端のボタンでまとめて既読になる） */
  checked: Set<number>;
  onToggleCheck: (id: number) => void;
  /** 話題の束の「この件を既読にする印」。対象 id（未読メンバー）に印を付ける / 外す */
  onSetChecks: (ids: number[], on: boolean) => void;
  /** タイトルの文字サイズ（px）。判断用の 1 行はここから少し小さくして揃える */
  fontSize: number;
}

// これ以上のメンバーがいる束は、先頭のボタンが画面の外に出うるので末尾にも同じボタンを置く
const LONG_STORY_MEMBERS = 3;

// 判断用の 1 行はタイトルより GIST_OFFSET_PX 小さく（ただし GIST_MIN_PX 未満にはしない）
const GIST_OFFSET_PX = 3;
const GIST_MIN_PX = 12;

// 要約の箇条書きの先頭記号（「・」「-」「*」）
const BULLET = /^[・\-*•]\s*/;

/** gist が未生成のときの代わりに出す、要約の最初の 1 行 */
function fallbackGist(h: Headline): string | null {
  const first = (h.ai_summary ?? '').split('\n').map(l => l.trim()).find(l => l.length > 0);
  return first ? first.replace(BULLET, '') : null;
}

interface RowProps {
  h: Headline;
  selected: boolean;
  checked: boolean;
  expanded: boolean;
  fontSize: number;
  onSelect: (id: number) => void;
  onToggleCheck: (id: number) => void;
  onToggleExpand: (id: number) => void;
  onToggleSave: (id: number, isSaved: boolean) => void;
}

// 600 行以上を並べるので、チェックや展開の切り替えで他の行まで描き直さないよう memo にする
// （props はどれも同一性が安定している: 行ごとに変わるのは h / selected / checked / expanded だけ）
const HeadlineRow = memo(function HeadlineRow({
  h, selected, checked, expanded, fontSize, onSelect, onToggleCheck, onToggleExpand, onToggleSave,
}: RowProps) {
  const gist = h.gist ?? fallbackGist(h);
  const isFallback = h.gist == null && gist != null;

  return (
    <div
      data-article-id={h.id}
      onClick={() => onSelect(h.id)}
      className={`flex items-start gap-2 px-3 py-2 cursor-pointer border-b border-gray-50 dark:border-gray-900 hover:bg-gray-50 dark:hover:bg-gray-800/50 ${
        selected ? 'bg-blue-50 dark:bg-blue-900/20' : ''
      } ${h.is_read ? 'opacity-50' : ''}`}
    >
      <div className="flex-1 min-w-0" style={{ fontSize }}>
        <div className={`break-words leading-normal ${h.is_read ? '' : 'font-semibold text-gray-900 dark:text-gray-100'}`}>
          {h.title}
          <span className="ml-1.5 text-xs font-normal text-gray-400">
            ─ {h.feed_title} · {timeAgo(h.published_at)}
          </span>
        </div>
        {gist && (
          <div
            onClick={(e) => { e.stopPropagation(); onToggleExpand(h.id); }}
            style={{ fontSize: Math.max(GIST_MIN_PX, fontSize - GIST_OFFSET_PX) }}
            className={`mt-0.5 leading-snug break-words ${
              isFallback ? 'italic text-gray-400 dark:text-gray-500' : 'text-gray-600 dark:text-gray-300'
            }`}
            title="タップで要約全体を開閉"
          >
            <span className="mr-1 text-xs text-gray-400">{expanded ? '▾' : '▸'}</span>
            {gist}
          </div>
        )}
        {expanded && h.ai_summary && (
          <div className="mt-1 whitespace-pre-line rounded bg-gray-50 dark:bg-gray-800/60 px-2 py-1 text-xs leading-relaxed text-gray-600 dark:text-gray-300">
            {h.ai_summary}
          </div>
        )}
      </div>
      <button
        onClick={(e) => {
          e.stopPropagation();
          onToggleSave(h.id, !h.is_saved);
        }}
        className={`shrink-0 leading-none ${h.is_saved ? 'text-yellow-500' : 'text-gray-300 hover:text-yellow-400'}`}
        title={h.is_saved ? 'Unsave' : 'Save'}
      >
        {h.is_saved ? '★' : '☆'}
      </button>
      {/* 指で押せるよう、見た目（20px）より広い押下範囲をラベルに持たせる。★ の押下範囲と重ならないよう左は負マージンにしない */}
      <label
        onClick={(e) => e.stopPropagation()}
        // クリックでフォーカスを取らない（取ると次の Space でチェックも動いてしまう）
        onMouseDown={(e) => e.preventDefault()}
        className="-my-2 -mr-2 shrink-0 cursor-pointer p-2"
      >
        <input
          type="checkbox"
          checked={checked}
          onChange={() => onToggleCheck(h.id)}
          disabled={h.is_read}
          aria-label={`既読にする: ${h.title}`}
          title="既読にする印（下端のボタンでまとめて既読になる）"
          className="block h-5 w-5 accent-blue-600"
        />
      </label>
    </div>
  );
});

/**
 * 見出しスキャン表示。ジャンル別に、1 記事 1 行（タイトル + 判断用の 1 行）で並べる。
 * 同じ話題の記事は束ねて字下げで並べるが、畳まない（全員のタイトルと 1 行を出したまま）
 */
export function HeadlineList({ groups, selectedId, onSelect, checked, onToggleCheck, onSetChecks, fontSize }: Props) {
  const [expanded, setExpanded] = useState<Set<number>>(() => new Set());
  const toggleExpand = useCallback((id: number) => {
    setExpanded(prev => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }, []);
  // ★ の更新用ミューテーションは行ごとではなく 1 つだけ持つ（行ごとに持つと数百のオブザーバーになる）
  const { mutate: updateArticle } = useUpdateArticle();
  const toggleSave = useCallback(
    (id: number, isSaved: boolean) => updateArticle({ id, data: { is_saved: isSaved } }),
    [updateArticle],
  );

  const renderRow = (h: Headline) => (
    <HeadlineRow
      key={h.id}
      h={h}
      selected={h.id === selectedId}
      checked={checked.has(h.id)}
      expanded={expanded.has(h.id)}
      fontSize={fontSize}
      onSelect={onSelect}
      onToggleCheck={onToggleCheck}
      onToggleExpand={toggleExpand}
      onToggleSave={toggleSave}
    />
  );

  // その場では既読にしない: 束の未読メンバー全員に印を付ける（全員に付いていれば外す）。既読になるのは末尾のボタンを押したとき
  const storyCheckButton = (unreadIds: number[]) => {
    const allChecked = unreadIds.length > 0 && unreadIds.every(id => checked.has(id));
    return (
      <button
        type="button"
        onClick={() => onSetChecks(unreadIds, !allChecked)}
        onMouseDown={(e) => e.preventDefault()}
        disabled={unreadIds.length === 0}
        className={`shrink-0 rounded px-2 py-1 text-xs font-normal disabled:opacity-40 ${
          allChecked
            ? 'bg-blue-100 text-blue-700 hover:bg-blue-200 dark:bg-blue-900/40 dark:text-blue-200'
            : 'bg-gray-100 dark:bg-gray-800 hover:bg-gray-200 dark:hover:bg-gray-700'
        }`}
      >
        {allChecked ? '✓ この件に印あり（外す）' : 'この件を既読にする'}
      </button>
    );
  };

  return (
    <div>
      {groups.map(group => (
        <section key={group.key}>
          <h3 className="px-3 pt-2 pb-0.5 text-xs font-semibold text-gray-500 dark:text-gray-400 border-b border-gray-200 dark:border-gray-700">
            {group.label}
            <span className="ml-1 font-normal text-gray-400">({group.unread}/{group.total})</span>
          </h3>
          {group.entries.map(entry => {
            if (entry.kind === 'row') return renderRow(entry.item);
            const unreadIds = entry.items.filter(h => !h.is_read).map(h => h.id);
            return (
              <div key={`story-${entry.storyId}`} className="border-b border-gray-100 dark:border-gray-800">
                <div className="flex items-center gap-2 px-3 pt-2 text-sm font-semibold text-gray-700 dark:text-gray-200">
                  <span className="min-w-0 flex-1 break-words">
                    ■ {entry.label}
                    <span className="ml-1 text-xs font-normal text-gray-400">（{entry.items.length}件）</span>
                  </span>
                  {storyCheckButton(unreadIds)}
                </div>
                <div className="ml-4 border-l-2 border-gray-200 dark:border-gray-700">
                  {entry.items.map(renderRow)}
                </div>
                {/* 長い束は先頭のボタンが画面の外になるので、末尾にも同じボタンを置く */}
                {entry.items.length >= LONG_STORY_MEMBERS && (
                  <div className="flex justify-end px-3 py-1.5">{storyCheckButton(unreadIds)}</div>
                )}
              </div>
            );
          })}
        </section>
      ))}
    </div>
  );
}
