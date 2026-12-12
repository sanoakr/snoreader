import { useUpdateArticle } from '../../hooks/useArticles';
import type { HeadlinePageGroup } from './headlineGroups';
import { timeAgo } from './timeAgo';

interface Props {
  groups: HeadlinePageGroup[];
  selectedId: number | null;
  onSelect: (id: number) => void;
}

/**
 * 見出しスキャン表示の 1 ページ分。1 記事 1 行（長いタイトルは折り返す）でジャンル別に並べる。
 * グループ見出しの件数はページ内ではなくグループ全体（未読/全件）
 */
export function HeadlineList({ groups, selectedId, onSelect }: Props) {
  const updateArticle = useUpdateArticle();

  return (
    <div>
      {groups.map(group => {
        return (
          <section key={group.key}>
            <h3 className="px-3 pt-2 pb-0.5 text-xs font-semibold text-gray-500 dark:text-gray-400 border-b border-gray-200 dark:border-gray-700">
              {group.label}
              {group.continued && <span className="ml-1 font-normal text-gray-400">（続き）</span>}
              <span className="ml-1 font-normal text-gray-400">({group.unread}/{group.total})</span>
            </h3>
            {group.items.map(h => (
              <div
                key={h.id}
                data-article-id={h.id}
                onClick={() => onSelect(h.id)}
                className={`flex items-start gap-2 px-3 py-1.5 cursor-pointer text-[15px] border-b border-gray-50 dark:border-gray-900 hover:bg-gray-50 dark:hover:bg-gray-800/50 ${
                  h.id === selectedId ? 'bg-blue-50 dark:bg-blue-900/20' : ''
                } ${h.is_read ? 'opacity-50' : ''}`}
              >
                <span className={`flex-1 min-w-0 break-words leading-normal ${h.is_read ? '' : 'font-semibold text-gray-900 dark:text-gray-100'}`}>
                  {h.title}
                  <span className="ml-1.5 text-xs font-normal text-gray-400">
                    ─ {h.feed_title} · {timeAgo(h.published_at)}
                  </span>
                </span>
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
            ))}
          </section>
        );
      })}
    </div>
  );
}
