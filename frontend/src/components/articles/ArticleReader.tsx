import { memo, useEffect, useMemo, useRef, useState } from 'react';
import katex from 'katex';
import 'katex/dist/katex.min.css';
import DOMPurify from 'dompurify';
import { useQuery } from '@tanstack/react-query';

const PROFILE_IMG_HOSTS = ['byline-pctr.c.yimg.jp'];

// アニメ GIF はスクロールしていなくてもデコードが走り続け、iOS 系ブラウザでは
// 画面全体の再描画（点滅）を招く。大きいものだけタップされるまで読み込まない。
const GIF_SRC_RE = /\.gif(?:[?#]|$)/i;
// この面積 (≒200x200) 未満の GIF は据え置きにしない。アイコン程度のデコードは
// 軽く、逆に遅延させると小さな画像のために大きな枠が出てしまう
const GIF_DEFER_MIN_AREA = 40_000;
// この px 以下の画像は計測ビーコンや遅延読み込みのスペーサーで、本文ではない
// (Togetter は実 URL を JS で差し込むため 1x1 の p.gif がアイコンの数だけ並ぶ)
const SPACER_MAX_PX = 2;
// 遅延読み込み用の 1x1 プレースホルダ GIF のファイル名。v0.15.1 以前に抽出した記事には
// 別の <img> の宣言サイズ (1200x630) が誤って焼き込まれており、寸法では見分けられない
const SPACER_GIF_RE = /\/(?:p|blank|spacer|pixel|transparent|1x1)\.gif(?:[?#]|$)/i;

// DOMPurify の設定: 記事コンテンツに必要なタグ・属性を許可しつつスクリプトを排除
// code.math-tex[data-latex] はバックエンドが数式保護のために挿入するタグ
const PURIFY_CONFIG: Parameters<typeof DOMPurify.sanitize>[1] = {
  ADD_TAGS: ['math', 'mrow', 'mi', 'mo', 'mn', 'msup', 'msub', 'mfrac', 'mspace', 'mtext', 'table', 'thead', 'tbody', 'tr', 'th', 'td'],
  // width/height はバックエンドが埋めた表示寸法。落とすと領域予約が効かなくなる
  ADD_ATTR: ['data-latex', 'data-display', 'colspan', 'rowspan', 'referrerpolicy', 'loading', 'style', 'target', 'rel', 'width', 'height'],
  FORBID_TAGS: ['script', 'style', 'iframe', 'form', 'input', 'button'],
  FORBID_ATTR: ['onerror', 'onload', 'onclick', 'onmouseover'],
};

function sanitizeContent(html: string): string {
  // <a> は void element ではないため <a href="..."/> は開いたままになる。
  // Qiita 等のセクションアンカーで頻出するため明示的に閉じる。
  html = html.replace(/<a(\b[^>]*)\/>/gi, '<a$1></a>');

  // Gigazine 等: <p>・</p><a href="...">text</a> を <p>・<a>text</a></p> に統合する。
  // 弾丸文字だけの <p> の直後に裸の <a> が続くと別行に分離して描画されるため。
  html = html.replace(
    /<p>\s*(?:<strong>)?([・•●◆▶])\s*(?:<\/strong>)?\s*<\/p>\s*(<a\b[^>]*>[\s\S]*?<\/a>)/g,
    '<p>$1$2</p>',
  );

  // <img> タグ: プロフィール画像除去・GIF の遅延再生・読み込み方式の決定
  html = html.replace(/<img\b[^>]*>/gi, tag => {
    const m = tag.match(/src="([^"]*)"/i);
    if (!m) return tag;
    const src = m[1];
    try {
      if (PROFILE_IMG_HOSTS.includes(new URL(src).hostname)) return '';
    } catch { /* ignore */ }

    if (SPACER_GIF_RE.test(src)) return '';

    // バックエンドが抽出時に埋めた表示寸法。あればブラウザが領域を予約する
    const width = tag.match(/\bwidth="(\d+)"/i)?.[1];
    const height = tag.match(/\bheight="(\d+)"/i)?.[1];
    const hasSize = !!(width && height);
    const w = Number(width);
    const h = Number(height);

    // スペーサー・ビーコンは本文ではないので消す
    if (hasSize && w <= SPACER_MAX_PX && h <= SPACER_MAX_PX) return '';

    // 大きいと判っているアニメ GIF だけタップ再生にする。
    // 寸法が判るのは抽出時に埋めた記事だけで、判らない旧記事はそのまま出す——
    // Togetter / Posfie は実 URL を JS で差し込むため 1x1 スペーサーが数十枚並び、
    // 判らないものまで据え置くと中身のない枠がその数だけ出てしまう。
    // 小さい GIF もアイコン程度のデコードなので据え置かない
    if (GIF_SRC_RE.test(src) && hasSize && w * h >= GIF_DEFER_MIN_AREA) {
      // 再生後とまったく同じ箱を置くので、タップしても本文の位置はずれない
      return `<span class="gif-play" data-gif-src="${src}" data-gif-w="${width}" data-gif-h="${height}" style="width:${width}px;aspect-ratio:${width}/${height};">▶ GIF を再生</span>`;
    }

    if (hasSize) {
      // 高さが予約済みなので、遅延読み込みでもレイアウトは動かない
      if (!tag.includes('loading=')) {
        tag = tag.replace('<img', '<img loading="lazy"');
      }
      return tag;
    }

    // 寸法不明（抽出が古い記事）: 遅延読み込みだと読んでいる最中に画像 1 枚ごと
    // 数百 px 伸びてスクロール位置が飛ぶ。まだ先頭にいるうちに伸びきるよう
    // 即時読み込みに切り替える
    return tag.replace(/\s*loading="[^"]*"/i, '');
  });

  // DOMPurify でスクリプト・危険なイベント属性を除去
  return DOMPurify.sanitize(html, PURIFY_CONFIG) as unknown as string;
}
import { getArticle } from '../../api/client';
import { useUpdateArticle, useSummarizeArticle, useSuggestTags, useExtractContent, useRelatedArticles } from '../../hooks/useArticles';
import { Spinner } from '../common/Spinner';
import { useAddTag, useRemoveTag, useTags } from '../../hooks/useTags';
import { ArticleChatPanel } from './ArticleChatPanel';
import type { TagSuggestion } from '../../types';

// 本文の文字サイズ（px）。端末ごとに変えられるよう localStorage に持つ
const BODY_FONT_KEY = 'snoreader_reader_font_px';
const BODY_FONT_DEFAULT = 16;
const BODY_FONT_MIN = 12;
const BODY_FONT_MAX = 30;
const BODY_FONT_STEP = 1;

function loadBodyFont(): number {
  const n = Number(localStorage.getItem(BODY_FONT_KEY));
  return Number.isFinite(n) && n >= BODY_FONT_MIN && n <= BODY_FONT_MAX ? n : BODY_FONT_DEFAULT;
}

interface Props {
  articleId: number;
  tagLang: 'en' | 'ja';
  aiAvailable: boolean;
  onPrev?: () => void;
  onNext?: () => void;
  onSelect?: (id: number) => void;
  scrollRef?: React.RefObject<HTMLDivElement | null>;
  /** false のとき Space で本文をスクロールしない（見出し表示では Space を一覧のスクロールに使う） */
  spaceScroll?: boolean;
  /** モバイルで左スワイプしたとき（元の一覧に戻る） */
  onBack?: () => void;
}

export const ArticleReader = memo(function ArticleReader({ articleId, tagLang, aiAvailable, onPrev, onNext, onSelect, scrollRef, spaceScroll = true, onBack }: Props) {
  const containerRef = useRef<HTMLDivElement>(null);
  const [bodyFont, setBodyFont] = useState<number>(loadBodyFont);
  const changeBodyFont = (delta: number) => {
    setBodyFont(prev => {
      const next = Math.min(BODY_FONT_MAX, Math.max(BODY_FONT_MIN, prev + delta));
      localStorage.setItem(BODY_FONT_KEY, String(next));
      return next;
    });
  };
  const touchStartX = useRef(0);
  const touchStartY = useRef(0);
  // ピンチ（2 本指）操作を含むジェスチャは前後記事ナビゲーションにしない
  const multiTouchRef = useRef(false);
  // Stable refs so the swipe effect only attaches once; always reads latest callbacks
  const onNextRef = useRef(onNext);
  useEffect(() => { onNextRef.current = onNext; }, [onNext]);
  const onBackRef = useRef(onBack);
  useEffect(() => { onBackRef.current = onBack; }, [onBack]);
  const summarizeTried = useRef(false);
  const suggestTried = useRef(false);
  const { data: article, isLoading } = useQuery({
    queryKey: ['article', articleId],
    queryFn: () => getArticle(articleId),
  });
  const sanitizedContent = useMemo(
    () => article?.content ? sanitizeContent(article.content) : null,
    [article?.content],
  );
  const updateArticle = useUpdateArticle();
  const summarizeArticle = useSummarizeArticle();
  const extractContent = useExtractContent();
  const suggestTags = useSuggestTags();
  const addTag = useAddTag();
  const removeTag = useRemoveTag();
  const { data: existingTags } = useTags();
  const { data: relatedArticles } = useRelatedArticles(articleId);
  const [tagInput, setTagInput] = useState('');
  const [showTagInput, setShowTagInput] = useState(false);
  const [suggestedTags, setSuggestedTags] = useState<TagSuggestion[]>([]);

  // Reset attempt flags when article changes
  useEffect(() => {
    summarizeTried.current = false;
    suggestTried.current = false;
    setSuggestedTags([]);
  }, [articleId]);

  // Auto-mark as read when article is opened
  useEffect(() => {
    if (article && !article.is_read) {
      updateArticle.mutate({ id: article.id, data: { is_read: true } });
    }
  }, [article?.id]); // eslint-disable-line react-hooks/exhaustive-deps

  // Scroll to top on article change (iOS Safari needs explicit scrollTop reset)
  useEffect(() => {
    containerRef.current?.scrollTo(0, 0);
  }, [articleId]);

  // Space / Shift+Space scrolls the article pane regardless of focus
  useEffect(() => {
    if (!spaceScroll) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key !== ' ') return;
      const target = e.target as HTMLElement;
      if (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.isContentEditable) return;
      if (document.body.dataset.modalOpen) return;
      e.preventDefault();
      const amount = window.innerHeight * 0.8;
      containerRef.current?.scrollBy({ top: e.shiftKey ? -amount : amount, behavior: 'smooth' });
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [spaceScroll]);

  // GIF プレースホルダのタップで実物に差し替える。本文は innerHTML なので
  // KaTeX と同様にコンテナ側のイベント委譲で拾う
  const handleContentClick = (e: React.MouseEvent<HTMLDivElement>) => {
    const holder = (e.target as HTMLElement).closest<HTMLElement>('[data-gif-src]');
    const src = holder?.dataset.gifSrc;
    if (!holder || !src) return;
    const img = document.createElement('img');
    img.src = src;
    img.alt = '';
    img.referrerPolicy = 'no-referrer';
    const w = holder.dataset.gifW;
    const h = holder.dataset.gifH;
    if (w && h) {
      img.width = Number(w);
      img.height = Number(h);
    }
    holder.replaceWith(img);
  };

  // 水平スワイプ (モバイル): 右へ引き込むと一覧に戻る、左へ送ると次の記事
  const handleTouchStart = (e: React.TouchEvent<HTMLDivElement>) => {
    if (e.touches.length > 1) multiTouchRef.current = true;
    else multiTouchRef.current = false;
    touchStartX.current = e.touches[0].clientX;
    touchStartY.current = e.touches[0].clientY;
  };
  const handleTouchMove = (e: React.TouchEvent<HTMLDivElement>) => {
    if (e.touches.length > 1) multiTouchRef.current = true;
  };
  const handleTouchEnd = (e: React.TouchEvent<HTMLDivElement>) => {
    // 2 本指が触れた時点で無効。最後の指が離れるまでフラグを維持する
    if (multiTouchRef.current) {
      if (e.touches.length === 0) multiTouchRef.current = false;
      return;
    }
    const dx = e.changedTouches[0].clientX - touchStartX.current;
    const dy = e.changedTouches[0].clientY - touchStartY.current;
    if (Math.abs(dx) < 60 || Math.abs(dx) < Math.abs(dy)) return;
    // 指を右へ動かす（左端から引き込む）: 元の一覧へ戻る / 指を左へ動かす: 次の記事
    // （前の記事は右下の ↑ ボタン）
    if (dx > 0) onBackRef.current?.();
    else onNextRef.current?.();
  };

  // Auto-generate AI summary if not yet available
  useEffect(() => {
    if (article && !article.ai_summary && aiAvailable && !summarizeTried.current) {
      summarizeTried.current = true;
      summarizeArticle.mutate(article.id);
    }
  }, [article?.id, aiAvailable]); // eslint-disable-line react-hooks/exhaustive-deps

  // Auto-suggest tags once AI summary is available (saved or not).
  // Existing tags come first and are flagged so the UI can color-code them.
  useEffect(() => {
    if (article && article.ai_summary && aiAvailable && !suggestTried.current) {
      suggestTried.current = true;
      suggestTags.mutate(article.id, {
        onSuccess: (suggestions) => {
          const existing = existingTags ?? [];
          const merged = suggestions.map(s => ({
            ...s,
            existing: existing.some(e => e.name.toLowerCase() === s.name.toLowerCase()),
          }));
          merged.sort((a, b) => Number(!!b.existing) - Number(!!a.existing));
          setSuggestedTags(merged);
        },
      });
    }
  }, [article?.id, article?.ai_summary, aiAvailable]); // eslint-disable-line react-hooks/exhaustive-deps

  if (isLoading) {
    return <div className="flex justify-center p-10"><Spinner /></div>;
  }

  if (!article) {
    return <div className="p-6 text-gray-400">Article not found</div>;
  }

  const publishedDate = article.published_at
    ? new Date(article.published_at).toLocaleDateString('ja-JP', {
        year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit',
      })
    : '';

  const handleAddTag = (e: React.FormEvent) => {
    e.preventDefault();
    if (!tagInput.trim()) return;
    addTag.mutate(
      { articleId: article.id, name: tagInput.trim() },
      {
        onSuccess: () => { setTagInput(''); setShowTagInput(false); },
        onError: (err) => { alert((err as Error).message); },
      }
    );
  };

  const handleSuggestTags = () => {
    suggestTags.mutate(article.id, {
      onSuccess: (suggestions) => {
        const existing = existingTags ?? [];
        const merged = suggestions.map(s => ({
          ...s,
          existing: existing.some(e => e.name.toLowerCase() === s.name.toLowerCase()),
        }));
        merged.sort((a, b) => Number(!!b.existing) - Number(!!a.existing));
        setSuggestedTags(merged);
      },
    });
  };

  const handleAcceptTag = (suggestion: TagSuggestion) => {
    if (!article.is_saved) {
      // 未 Saved: 先に保存してから、押された候補だけを追加する
      updateArticle.mutate(
        { id: article.id, data: { is_saved: true } },
        {
          onSuccess: () => {
            addTag.mutate({ articleId: article.id, name: suggestion.name, name_ja: suggestion.name_ja });
          },
        },
      );
      setSuggestedTags(prev => prev.filter(t => t.name !== suggestion.name));
    } else {
      addTag.mutate({ articleId: article.id, name: suggestion.name, name_ja: suggestion.name_ja });
      setSuggestedTags(prev => prev.filter(t => t.name !== suggestion.name));
    }
  };

  // Existing-tag autocomplete for the manual input field.
  const attachedTagIds = new Set(article.tags?.map(t => t.id) ?? []);
  const _q = tagInput.trim().toLowerCase();
  const tagCandidates = _q
    ? (existingTags ?? [])
        .filter(t =>
          !attachedTagIds.has(t.id) &&
          (t.name.toLowerCase().includes(_q) || (t.name_ja ?? '').toLowerCase().includes(_q))
        )
        .slice(0, 8)
    : [];

  const handlePickExistingTag = (t: { name: string; name_ja: string | null }) => {
    addTag.mutate(
      { articleId: article.id, name: t.name, name_ja: t.name_ja },
      {
        onSuccess: () => { setTagInput(''); setShowTagInput(false); },
        onError: (err) => { alert((err as Error).message); },
      }
    );
  };

  const handleSaveToggle = () => {
    const willBeSaved = !article.is_saved;
    updateArticle.mutate(
      { id: article.id, data: { is_saved: willBeSaved } },
      {
        onSuccess: () => {
          if (willBeSaved && aiAvailable && !suggestTried.current) {
            suggestTried.current = true;
            suggestTags.mutate(article.id, {
              onSuccess: (suggestions) => {
                const existing = existingTags ?? [];
                const merged = suggestions.map(s => ({
                  ...s,
                  existing: existing.some(e => e.name.toLowerCase() === s.name.toLowerCase()),
                }));
                merged.sort((a, b) => Number(!!b.existing) - Number(!!a.existing));
                setSuggestedTags(merged);
              },
            });
          }
        },
      }
    );
  };

  return (
    <div
      ref={(el) => {
        containerRef.current = el;
        if (scrollRef) scrollRef.current = el;
      }}
      onTouchStart={handleTouchStart}
      onTouchMove={handleTouchMove}
      onTouchEnd={handleTouchEnd}
      data-reader-scroll
      className="h-screen overflow-y-auto overscroll-contain pt-12 md:pt-0"
    >
      <article className="relative max-w-3xl mx-auto p-6">
        <header className="mb-6">
          <h1 className="text-2xl font-bold text-gray-900 dark:text-gray-100 leading-tight mb-2">
            <a
              href={article.url}
              target="_blank"
              rel="noopener noreferrer"
              className="hover:text-blue-600 dark:hover:text-blue-400"
            >
              {article.title}
            </a>
          </h1>
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-sm text-gray-500">
            {article.feed_title && (
              <span className="font-medium text-gray-700 dark:text-gray-300">{article.feed_title}</span>
            )}
            {article.author && <span>by {article.author}</span>}
            {publishedDate && <span>{publishedDate}</span>}
          </div>
          <div className="mt-3 flex items-center gap-4">
            <button
              onClick={handleSaveToggle}
              disabled={updateArticle.isPending}
              className={`text-sm disabled:opacity-50 ${article.is_saved ? 'text-yellow-500' : 'text-gray-400 hover:text-yellow-500'}`}
            >
              {article.is_saved ? '★ Saved' : '☆ Save'}
            </button>
            <button
              onClick={() => updateArticle.mutate({ id: article.id, data: { is_read: !article.is_read } })}
              disabled={updateArticle.isPending}
              title={article.is_read ? 'Mark as unread' : 'Mark as read'}
              className={`text-sm disabled:opacity-50 ${article.is_read ? 'text-gray-400 hover:text-blue-500' : 'text-blue-500 hover:text-gray-400'}`}
            >
              {article.is_read ? '○ Unread' : '● Read'}
            </button>
            {/* 本文の文字サイズ（この端末だけに保存。一覧の見出しの A−/A+ とは別） */}
            <div className="ml-auto flex items-center gap-1" title={`本文の文字サイズ ${bodyFont}px（この端末だけに保存）`}>
              <button
                type="button"
                onClick={() => changeBodyFont(-BODY_FONT_STEP)}
                disabled={bodyFont <= BODY_FONT_MIN}
                aria-label="本文の文字を小さく"
                className="h-7 w-8 rounded bg-gray-100 text-xs text-gray-700 hover:bg-gray-200 disabled:opacity-40 dark:bg-gray-800 dark:text-gray-200 dark:hover:bg-gray-700"
              >
                A−
              </button>
              <button
                type="button"
                onClick={() => changeBodyFont(BODY_FONT_STEP)}
                disabled={bodyFont >= BODY_FONT_MAX}
                aria-label="本文の文字を大きく"
                className="h-7 w-8 rounded bg-gray-100 text-base text-gray-700 hover:bg-gray-200 disabled:opacity-40 dark:bg-gray-800 dark:text-gray-200 dark:hover:bg-gray-700"
              >
                A+
              </button>
            </div>
          </div>

          {/* Tags — only shown for saved articles */}
          {article.is_saved && (
            <div className="mt-3 flex items-center gap-1.5 flex-wrap">
              {article.tags?.map((tag) => (
                <span
                  key={tag.id}
                  className="inline-flex items-center gap-0.5 px-2 py-0.5 text-xs bg-gray-100 dark:bg-gray-800 text-gray-600 dark:text-gray-400 rounded"
                >
                  {tagLang === 'ja' && tag.name_ja ? tag.name_ja : tag.name}
                  <button
                    onClick={() => removeTag.mutate({ articleId: article.id, tagId: tag.id })}
                    className="text-gray-400 hover:text-red-500 ml-0.5"
                  >
                    ×
                  </button>
                </span>
              ))}
              {showTagInput ? (
                <div className="inline-flex flex-col gap-1">
                  <form onSubmit={handleAddTag}>
                    <input
                      type="text"
                      value={tagInput}
                      onChange={(e) => setTagInput(e.target.value)}
                      placeholder="英語 or 日本語"
                      className="w-32 px-1.5 py-0.5 text-xs border rounded dark:bg-gray-800 dark:border-gray-600"
                      autoFocus
                      onBlur={() => { setTimeout(() => { if (!tagInput) setShowTagInput(false); }, 150); }}
                      onKeyDown={(e) => { if (e.key === 'Escape') setShowTagInput(false); }}
                    />
                  </form>
                  {tagInput.trim() && tagCandidates.length > 0 && (
                    <div className="flex flex-wrap gap-1 max-w-xs">
                      {tagCandidates.map((t) => (
                        <button
                          key={t.id}
                          type="button"
                          onMouseDown={(e) => e.preventDefault()}
                          onClick={() => handlePickExistingTag(t)}
                          className="px-1.5 py-0.5 text-xs border border-blue-300 dark:border-blue-700 text-blue-600 dark:text-blue-400 rounded hover:bg-blue-50 dark:hover:bg-blue-900/30"
                        >
                          {tagLang === 'ja' && t.name_ja ? t.name_ja : t.name}
                        </button>
                      ))}
                    </div>
                  )}
                </div>
              ) : (
                <button
                  onClick={() => setShowTagInput(true)}
                  className="text-xs text-gray-400 hover:text-blue-500"
                >
                  + tag
                </button>
              )}
              {aiAvailable && !suggestedTags.length && !suggestTags.isPending && (
                <button
                  onClick={handleSuggestTags}
                  className="text-xs text-purple-400 hover:text-purple-600"
                >
                  AI suggest
                </button>
              )}
            </div>
          )}

          {/* AI suggested tags — shown for any article once available.
              Existing tags (blue) are listed before newly generated ones (purple). */}
          {suggestedTags.length > 0 && (
            <div className="mt-2 flex items-center gap-1.5 flex-wrap">
              <span className="text-xs text-gray-500 dark:text-gray-400">Suggested:</span>
              {suggestedTags.map((s) => (
                <button
                  key={s.name}
                  onClick={() => handleAcceptTag(s)}
                  title={s.existing ? 'Existing tag' : 'New tag (AI generated)'}
                  className={
                    s.existing
                      ? 'px-2 py-0.5 text-xs border border-blue-300 dark:border-blue-700 text-blue-600 dark:text-blue-400 rounded hover:bg-blue-50 dark:hover:bg-blue-900/30'
                      : 'px-2 py-0.5 text-xs border border-purple-300 dark:border-purple-700 text-purple-600 dark:text-purple-400 rounded hover:bg-purple-50 dark:hover:bg-purple-900/30'
                  }
                >
                  + {tagLang === 'ja' && s.name_ja ? s.name_ja : s.name}
                </button>
              ))}
              <button
                onClick={() => setSuggestedTags([])}
                className="text-xs text-gray-400 hover:text-gray-600"
              >
                dismiss
              </button>
            </div>
          )}

          {/* AI Summary — aiAvailable 時は初期から領域を確保してレイアウトシフトを防ぐ */}
          {article.ai_summary ? (
            <div className="mt-4 p-3 bg-purple-50 dark:bg-purple-900/20 rounded text-sm text-gray-700 dark:text-gray-300">
              <span className="text-xs font-medium text-purple-500 block mb-1">AI Summary</span>
              <ul className="space-y-1">
                {article.ai_summary.split('\n').filter(l => l.trim()).map((line, i) => (
                  <li key={i}>{line}</li>
                ))}
              </ul>
            </div>
          ) : aiAvailable ? (
            <div className="mt-4 p-3 bg-purple-50 dark:bg-purple-900/20 rounded">
              {summarizeArticle.isPending ? (
                <div className="flex items-center gap-2">
                  <Spinner size="sm" />
                  <span className="text-xs text-purple-400">Summarizing...</span>
                </div>
              ) : (
                <div className="space-y-2 animate-pulse">
                  <div className="h-2.5 bg-purple-200 dark:bg-purple-700/50 rounded w-full" />
                  <div className="h-2.5 bg-purple-200 dark:bg-purple-700/50 rounded w-11/12" />
                  <div className="h-2.5 bg-purple-200 dark:bg-purple-700/50 rounded w-4/5" />
                </div>
              )}
            </div>
          ) : null}
        </header>

        {/* Hero image — aspect-ratio で高さを事前確保してレイアウトシフトを防ぐ。
            両辺 200px 未満の著者アイコン等はコンテナごと非表示 */}
        {article.image_url && (
          <div
            className="w-full rounded-lg mb-4 overflow-hidden bg-gray-100 dark:bg-gray-800"
            style={{ aspectRatio: '16/9', maxHeight: '18rem' }}
            ref={(el) => {
              if (!el) return;
              const img = el.querySelector('img');
              if (img) {
                img.onload = () => {
                  if (img.naturalWidth < 200 && img.naturalHeight < 200) el.style.display = 'none';
                };
                img.onerror = () => { el.style.display = 'none'; };
              }
            }}
          >
            <img
              src={article.image_url}
              alt=""
              referrerPolicy="no-referrer"
              className="w-full h-full object-cover"
            />
          </div>
        )}

        {/* Article content */}
        <div className="flex justify-end mb-2">
          {/* まとめ記事の url はサイトの入口なので、本文を取り直すとリストが壊れる */}
          {!article.guid.startsWith('digest:') && <button
            onClick={() => extractContent.mutate(article.id, {
              onSuccess: () => { suggestTried.current = false; },
            })}
            disabled={extractContent.isPending}
            className="flex items-center gap-1 text-xs text-gray-400 hover:text-blue-500 disabled:opacity-50"
            title="Re-fetch article content"
          >
            {extractContent.isPending ? (
              <><Spinner size="sm" /><span>取得中...</span></>
            ) : '↺ 本文再取得'}
          </button>}
        </div>
        {extractContent.isPending ? (
          <div className="flex justify-center py-12">
            <Spinner />
          </div>
        ) : sanitizedContent ? (
          <div
            className="prose dark:prose-invert max-w-none [&_a]:target-blank"
            style={{ fontSize: bodyFont }}
            onClick={handleContentClick}
            ref={(el) => {
              if (!el) return;
              el.querySelectorAll('a').forEach(a => {
                a.target = '_blank';
                a.rel = 'noopener noreferrer';
              });
              // バックエンドが保護した数式タグを KaTeX でレンダリングする
              el.querySelectorAll<HTMLElement>('code.math-tex[data-latex]').forEach(code => {
                const latex = code.dataset.latex ?? '';
                const displayMode = code.dataset.display === 'display';
                try {
                  const rendered = katex.renderToString(latex, {
                    throwOnError: false,
                    displayMode,
                    output: 'html',
                  });
                  const wrapper = document.createElement(displayMode ? 'div' : 'span');
                  wrapper.className = displayMode ? 'math-block' : 'math-inline';
                  wrapper.innerHTML = rendered;
                  code.replaceWith(wrapper);
                } catch {
                  // 解析失敗時はそのまま raw LaTeX を表示
                  code.textContent = latex;
                }
              });
            }}
            dangerouslySetInnerHTML={{ __html: sanitizedContent }}
          />
        ) : (
          <div style={{ fontSize: bodyFont }} className="text-gray-600 dark:text-gray-400 leading-relaxed whitespace-pre-wrap">
            {article.summary || 'No content available.'}
          </div>
        )}

        {/* Related saved articles — タグ一致でランダム抽選。本文との区別は
            上の罫線と淡い背景カードで明示する */}
        {relatedArticles && relatedArticles.length > 0 && (
          <aside className="mt-10 pt-4 border-t border-gray-200 dark:border-gray-700">
            <h2 className="text-xs font-semibold uppercase tracking-wide text-gray-500 dark:text-gray-400 mb-2">
              Related saved
            </h2>
            <ul className="space-y-1.5">
              {relatedArticles.map((r) => {
                const date = r.published_at
                  ? new Date(r.published_at).toLocaleDateString('ja-JP', {
                      year: 'numeric', month: 'short', day: 'numeric',
                    })
                  : '';
                return (
                  <li key={r.id}>
                    <button
                      type="button"
                      onClick={() => onSelect?.(r.id)}
                      className="w-full text-left px-3 py-2 rounded bg-gray-50 dark:bg-gray-900/40 hover:bg-gray-100 dark:hover:bg-gray-800 transition-colors"
                    >
                      <div className="text-sm text-gray-800 dark:text-gray-200 line-clamp-2">
                        {r.title}
                      </div>
                      <div className="mt-0.5 text-xs text-gray-500 dark:text-gray-400 flex items-center gap-2">
                        {r.feed_title && <span className="truncate">{r.feed_title}</span>}
                        {date && <span className="shrink-0">{date}</span>}
                      </div>
                    </button>
                  </li>
                );
              })}
            </ul>
          </aside>
        )}
      </article>

      {/* Floating prev/next buttons — mobile only, pinned above the chat panel.
          Keep the frame visible even when one direction is disabled so the
          user always has an affordance to navigate. */}
      <div
        className="md:hidden fixed right-3 flex flex-col gap-2 z-20"
        style={{ bottom: 'calc(env(safe-area-inset-bottom, 0px) + 4rem)' }}
      >
          <button
            onClick={onPrev}
            disabled={!onPrev}
            className="w-11 h-11 flex items-center justify-center rounded-full bg-gray-800/80 dark:bg-gray-200/80 text-white dark:text-gray-900 shadow-lg disabled:opacity-30 active:scale-95 transition-transform backdrop-blur"
            aria-label="Previous article"
          >
            ↑
          </button>
          <button
            onClick={onNext}
            disabled={!onNext}
            className="w-11 h-11 flex items-center justify-center rounded-full bg-gray-800/80 dark:bg-gray-200/80 text-white dark:text-gray-900 shadow-lg disabled:opacity-30 active:scale-95 transition-transform backdrop-blur"
            aria-label="Next article"
          >
            ↓
          </button>
      </div>

      {aiAvailable && <ArticleChatPanel articleId={article.id} />}
    </div>
  );
});
