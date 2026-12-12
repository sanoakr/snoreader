import { useUpdateArticle } from '../../hooks/useArticles';
import type { HeadlineGroup } from './headlineGroups';
import { timeAgo } from './timeAgo';

interface Props {
  groups: HeadlineGroup[];
  selectedId: number | null;
  onSelect: (id: number) => void;
}

/**
 * 見出しスキャン表示。1 記事 1 行（長いタイトルは折り返す）でジャンル別に並べる。
 * ジャンル見出しは sticky にしない: 行に重なると「画面内にあるが実は隠れている行」が
 * 生まれ、ページ送りで見ていない見出しを既読にしてしまうため。
 */
export function HeadlineList({ groups, selectedId, onSelect }: Props) {
  const updateArticle = useUpdateArticle();

  return (
    <div>
      {groups.map(group => {
        const unread = group.items.filter(h => !h.is_read).length;
        return (
          <section key={group.key}>
            <h3 className="px-3 pt-3 pb-1 text-xs font-semibold text-gray-500 dark:text-gray-400 border-b border-gray-200 dark:border-gray-700">
              {group.label}
              <span className="ml-1 font-normal text-gray-400">({unread}/{group.items.length})</span>
            </h3>
            {group.items.map(h => (
              <div
                key={h.id}
                data-article-id={h.id}
                data-headline-unread={h.is_read ? undefined : 'true'}
                onClick={() => onSelect(h.id)}
                className={`flex items-start gap-2 px-3 py-1 cursor-pointer text-sm border-b border-gray-50 dark:border-gray-900 hover:bg-gray-50 dark:hover:bg-gray-800/50 ${
                  h.id === selectedId ? 'bg-blue-50 dark:bg-blue-900/20' : ''
                } ${h.is_read ? 'opacity-50' : ''}`}
              >
                <span className={`flex-1 min-w-0 break-words leading-snug ${h.is_read ? '' : 'font-semibold text-gray-900 dark:text-gray-100'}`}>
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
