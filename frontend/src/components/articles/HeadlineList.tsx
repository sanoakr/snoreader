import { useState } from 'react';
import { useUpdateArticle } from '../../hooks/useArticles';
import type { Headline } from '../../types';
import type { HeadlineGroup } from './headlineGroups';
import { timeAgo } from './timeAgo';

interface Props {
  groups: HeadlineGroup[];
  selectedId: number | null;
  onSelect: (id: number) => void;
  /** 「後で読む」の印を付けた記事の id（未読のまま残す） */
  checked: Set<number>;
  onToggleCheck: (id: number) => void;
  /** 話題の束の「この件を既読」。既読にする id（未読で印のないメンバー）を渡す */
  onMarkStoryRead: (ids: number[]) => void;
}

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
  onSelect: (id: number) => void;
  onToggleCheck: (id: number) => void;
  onToggleExpand: (id: number) => void;
}

function HeadlineRow({ h, selected, checked, expanded, onSelect, onToggleCheck, onToggleExpand }: RowProps) {
  const updateArticle = useUpdateArticle();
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
      <input
        type="checkbox"
        checked={checked}
        onChange={() => onToggleCheck(h.id)}
        onClick={(e) => e.stopPropagation()}
        // クリックでフォーカスを取らない（取ると次の Space でチェックも動いてしまう）
        onMouseDown={(e) => e.preventDefault()}
        disabled={h.is_read}
        title="後で読む（既読にせず未読のまま残す）"
        className="mt-1 shrink-0 h-4 w-4 accent-blue-600"
      />
      <div className="flex-1 min-w-0 text-[15px]">
        <div className={`break-words leading-normal ${h.is_read ? '' : 'font-semibold text-gray-900 dark:text-gray-100'}`}>
          {h.title}
          <span className="ml-1.5 text-xs font-normal text-gray-400">
            ─ {h.feed_title} · {timeAgo(h.published_at)}
          </span>
        </div>
        {gist && (
          <div
            onClick={(e) => { e.stopPropagation(); onToggleExpand(h.id); }}
            className={`mt-0.5 text-sm leading-snug break-words ${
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
          updateArticle.mutate({ id: h.id, data: { is_saved: !h.is_saved } });
        }}
        className={`shrink-0 leading-none ${h.is_saved ? 'text-yellow-500' : 'text-gray-300 hover:text-yellow-400'}`}
        title={h.is_saved ? 'Unsave' : 'Save'}
      >
        {h.is_saved ? '★' : '☆'}
      </button>
    </div>
  );
}

/**
 * 見出しスキャン表示。ジャンル別に、1 記事 1 行（タイトル + 判断用の 1 行）で並べる。
 * 同じ話題の記事は束ねて字下げで並べるが、畳まない（全員のタイトルと 1 行を出したまま）
 */
export function HeadlineList({ groups, selectedId, onSelect, checked, onToggleCheck, onMarkStoryRead }: Props) {
  const [expanded, setExpanded] = useState<Set<number>>(() => new Set());
  const toggleExpand = (id: number) =>
    setExpanded(prev => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  const renderRow = (h: Headline) => (
    <HeadlineRow
      key={h.id}
      h={h}
      selected={h.id === selectedId}
      checked={checked.has(h.id)}
      expanded={expanded.has(h.id)}
      onSelect={onSelect}
      onToggleCheck={onToggleCheck}
      onToggleExpand={toggleExpand}
    />
  );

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
            const markable = entry.items.filter(h => !h.is_read && !checked.has(h.id)).map(h => h.id);
            return (
              <div key={`story-${entry.storyId}`} className="border-b border-gray-100 dark:border-gray-800">
                <div className="flex items-center gap-2 px-3 pt-2 text-sm font-semibold text-gray-700 dark:text-gray-200">
                  <span className="min-w-0 flex-1 break-words">
                    ■ {entry.label}
                    <span className="ml-1 text-xs font-normal text-gray-400">（{entry.items.length}件）</span>
                  </span>
                  <button
                    type="button"
                    onClick={() => onMarkStoryRead(markable)}
                    onMouseDown={(e) => e.preventDefault()}
                    disabled={markable.length === 0}
                    className="shrink-0 rounded bg-gray-100 dark:bg-gray-800 px-2 py-1 text-xs font-normal hover:bg-gray-200 dark:hover:bg-gray-700 disabled:opacity-40"
                  >
                    この件を既読
                  </button>
                </div>
                <div className="ml-4 border-l-2 border-gray-200 dark:border-gray-700">
                  {entry.items.map(renderRow)}
                </div>
              </div>
            );
          })}
        </section>
      ))}
    </div>
  );
}
