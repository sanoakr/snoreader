import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { useAiStatus, useArticles, useExtractAction, useExtractFailed, useGenreCounts, useHeadlines, useMarkAllRead, useMarkRead, useSearchArticles, useUndismiss, useUpdateArticle } from '../../hooks/useArticles';
import { useTags, useBulkDeleteTags } from '../../hooks/useTags';
import type { Article, ArticleFilters } from '../../types';
import { getArticle } from '../../api/client';
import { ArticleCard } from './ArticleCard';
import { ArticleReader } from './ArticleReader';
import { HeadlineList } from './HeadlineList';
import { flattenEntries, groupHeadlines } from './headlineGroups';
import { Spinner } from '../common/Spinner';

const EXTRACT_STATUS_LABEL: Record<string, string> = {
  not_found: '404',
  forbidden: '403',
  error: 'error',
  empty: '本文空',
  skipped: 'skipped',
};

const EXTRACT_STATUS_COLOR: Record<string, string> = {
  not_found: 'bg-red-100 text-red-700 dark:bg-red-900/40 dark:text-red-300',
  forbidden: 'bg-orange-100 text-orange-700 dark:bg-orange-900/40 dark:text-orange-300',
  error: 'bg-amber-100 text-amber-700 dark:bg-amber-900/40 dark:text-amber-300',
  empty: 'bg-yellow-100 text-yellow-700 dark:bg-yellow-900/40 dark:text-yellow-300',
  skipped: 'bg-gray-200 text-gray-600 dark:bg-gray-700 dark:text-gray-300',
};

// 選択位置が読み込み済みリストの終端からこの件数以内に入ったら次ページを取得する
const NEXT_PAGE_LOOKAHEAD = 5;

// 前後移動・保存・元記事を開く操作に必要な最小限の項目。カードと見出しの両方が満たす
type NavItem = Pick<Article, 'id' | 'url' | 'is_saved'>;

// 見出し表示で Space が一覧をスクロールする量（表示領域の高さに対する割合）。
// 少し重ねて、スクロールの境目の行を見落とさないようにする
const SPACE_SCROLL_RATIO = 0.9;
// 「後で読む」の印を付けた記事の id。リロードしても残すため sessionStorage に持つ
// 印 = 「既読にする」記事。v0.24 までは逆（「後で読む」＝既読にしない）の意味で
// 'snoreader_headline_checked' に持っていたので、別のキーにして旧い印は捨てる
const HEADLINE_CHECKED_KEY = 'snoreader_headline_read_marks';
const LEGACY_HEADLINE_CHECKED_KEY = 'snoreader_headline_checked';

function loadHeadlineChecked(): Set<number> {
  try {
    sessionStorage.removeItem(LEGACY_HEADLINE_CHECKED_KEY);
    const parsed: unknown = JSON.parse(sessionStorage.getItem(HEADLINE_CHECKED_KEY) ?? '[]');
    return new Set(Array.isArray(parsed) ? parsed.filter((v): v is number => typeof v === 'number') : []);
  } catch {
    return new Set();
  }
}

// 見出しのタイトルの文字サイズ（px）。端末ごとに変えられるよう localStorage に持つ
const HEADLINE_FONT_KEY = 'snoreader_headline_font_px';
const HEADLINE_FONT_DEFAULT = 19;
const HEADLINE_FONT_MIN = 13;
const HEADLINE_FONT_MAX = 28;
const HEADLINE_FONT_STEP = 1;

function loadHeadlineFont(): number {
  const n = Number(localStorage.getItem(HEADLINE_FONT_KEY));
  return Number.isFinite(n) && n >= HEADLINE_FONT_MIN && n <= HEADLINE_FONT_MAX ? n : HEADLINE_FONT_DEFAULT;
}

function ExtractStatusBadge({ status }: { status: string | null | undefined }) {
  if (!status) return null;
  const label = EXTRACT_STATUS_LABEL[status] ?? status;
  const color = EXTRACT_STATUS_COLOR[status] ?? EXTRACT_STATUS_COLOR.error;
  return <span className={`text-xs px-1.5 py-0.5 rounded font-mono ${color}`}>{label}</span>;
}

function DismissedBadge({ dismissedAt }: { dismissedAt: string | null | undefined }) {
  if (!dismissedAt) return null;
  return (
    <span className="text-xs px-1.5 py-0.5 rounded font-mono bg-gray-200 text-gray-600 dark:bg-gray-700 dark:text-gray-300">
      非表示
    </span>
  );
}

interface Props {
  filters: ArticleFilters;
  onFilterChange: (f: ArticleFilters) => void;
  tagLang: 'en' | 'ja';
  onTotalChange?: (total: number) => void;
}

export function ArticleList({ filters, onFilterChange, tagLang, onTotalChange }: Props) {
  const queryClient = useQueryClient();
  const [selectedId, setSelectedId] = useState<number | null>(null);
  // リスト外の記事 (Related saved) を開いている間、前後ナビゲーションの基準に
  // する「飛び元」記事 ID。リスト内の記事を開いている間は null。
  const [anchorId, setAnchorId] = useState<number | null>(null);
  const [searchQuery, setSearchQuery] = useState('');
  const searchRef = useRef<HTMLInputElement>(null);
  const sentinelRef = useRef<HTMLDivElement>(null);
  const listRef = useRef<HTMLDivElement>(null);
  // Keeps the selected article visible across background refetches (e.g. in Unread view)
  const pinnedArticleRef = useRef<Article | null>(null);

  const isExtractFailedView = !!filters.extract_failed;
  const isUnreadView = filters.is_read === false && !isExtractFailedView;
  const isSearching = searchQuery.length > 0;
  // 通常の一覧（All / Unread / Read・フィード・ジャンル・タグ）は常に見出し一覧で出す。
  // 推薦・保存・非表示・取得失敗・検索中は見出し版が無い（ジャンル別の全件取得が前提）のでカード
  const headlineAvailable = !filters.recommended && !filters.unrecommended && !filters.is_saved
    && !filters.dismissed && !isExtractFailedView && !isSearching;
  const isHeadline = headlineAvailable;
  const {
    data,
    fetchNextPage,
    hasNextPage,
    isFetchingNextPage,
    isLoading: isArticlesLoading,
  } = useArticles(
    isExtractFailedView ? { ...filters, extract_failed: undefined } : filters,
    isUnreadView,
    // 見出し表示中はカード用の一覧を使わないので取りに行かない
    !isHeadline,
  );

  // ページ全体を再読み込みする（r キー・モバイルのプルダウン共通）。
  // 再読み込み後は selectedId が空になり、モバイルでは自動選択もしないため記事一覧が出る。
  // 今のビュー（filters）だけは App.tsx が sessionStorage から復元できるよう退避しておく
  const reloadPage = useCallback(() => {
    try { sessionStorage.setItem('snoreader_nav', JSON.stringify(filters)); } catch { /* ignore */ }
    window.location.reload();
  }, [filters]);

  // 誤操作での更新を避けるため、十分な距離を引いた状態で一定時間保持して初めて「準備完了」にする
  const PULL_THRESHOLD = 140;
  const PULL_HOLD_MS = 800;
  const pullStartYRef = useRef<number | null>(null);
  const pullArmedRef = useRef(false);
  const pullTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const [isPulling, setIsPulling] = useState(false);
  const [pullDistance, setPullDistance] = useState(0);
  const [pullArmed, setPullArmed] = useState(false);

  const resetListPull = () => {
    pullStartYRef.current = null;
    pullArmedRef.current = false;
    if (pullTimerRef.current) { clearTimeout(pullTimerRef.current); pullTimerRef.current = null; }
    setPullArmed(false);
    setPullDistance(0);
  };

  const handleListTouchStart = (e: React.TouchEvent) => {
    // 2 本指以上（ピンチ等）はプルとして扱わない
    if (e.touches.length > 1) { resetListPull(); return; }
    if ((listRef.current?.scrollTop ?? 0) === 0) {
      pullStartYRef.current = e.touches[0].clientY;
    }
  };
  const handleListTouchMove = (e: React.TouchEvent) => {
    if (e.touches.length > 1) { resetListPull(); return; }
    if (pullStartYRef.current === null || isPulling) return;
    const dy = e.touches[0].clientY - pullStartYRef.current;
    setPullDistance(dy > 0 ? Math.min(dy, PULL_THRESHOLD * 1.2) : 0);
    if (dy >= PULL_THRESHOLD) {
      if (!pullArmedRef.current && pullTimerRef.current === null) {
        pullTimerRef.current = setTimeout(() => {
          pullTimerRef.current = null;
          pullArmedRef.current = true;
          setPullArmed(true);
        }, PULL_HOLD_MS);
      }
    } else {
      // 閾値を割ったらホールドをやり直し
      if (pullTimerRef.current) { clearTimeout(pullTimerRef.current); pullTimerRef.current = null; }
      pullArmedRef.current = false;
      setPullArmed(false);
    }
  };
  const handleListTouchEnd = () => {
    const armed = pullArmedRef.current;
    resetListPull();
    if (armed) {
      setIsPulling(true);
      reloadPage();
    }
  };

  const extractFailed = useExtractFailed();
  const extractAct = useExtractAction();

  const searchResults = useSearchArticles(searchQuery, { feed_id: filters.feed_id, is_saved: filters.is_saved });
  const markAllRead = useMarkAllRead();
  const undismiss = useUndismiss();
  const updateArticle = useUpdateArticle();
  const { data: aiStatus } = useAiStatus();
  const aiAvailable = aiStatus?.available ?? false;
  const { data: tags } = useTags();
  const bulkDeleteTags = useBulkDeleteTags();
  const { data: genreCounts } = useGenreCounts();

  const selectedTag = filters.tag_id != null ? tags?.find(t => t.id === filters.tag_id) : null;
  // 一括操作ボタンの確認件数・表示名は、現在のビューの total ではなく
  // 「そのジャンルの未読件数」（= mark-all-read が実際に処理する件数）から取る。
  // total は is_read タブ（Unread/All/Read）次第で変わってしまい、一致しない。
  // 親を選んでいるときは子を含む合計、「その他」を選んでいるときは直下だけ。
  const flatGenreCounts = useMemo(
    () => (genreCounts ?? []).flatMap(g => [g, ...g.children]),
    [genreCounts],
  );
  const genreCountEntry = filters.genre
    ? flatGenreCounts.find(g => g.genre === filters.genre)
    : undefined;
  const genreLabel = genreCountEntry?.label_ja ?? filters.genre ?? '';
  const genreUnreadCount = filters.genre_exact
    ? genreCountEntry?.direct_count ?? 0
    : genreCountEntry?.unread_count ?? 0;

  const isLoading = isExtractFailedView
    ? extractFailed.isLoading
    : isSearching
      ? searchResults.isLoading
      : isArticlesLoading;

  const articles: Article[] = isExtractFailedView
    ? (extractFailed.data ?? [])
    : isSearching
      ? (searchResults.data?.items ?? [])
      : (data?.pages.flatMap(p => p.items) ?? []);

  const total = isExtractFailedView
    ? (extractFailed.data?.length ?? 0)
    : isSearching
      ? (searchResults.data?.total ?? 0)
      : (data?.pages[0]?.total ?? 0);

  const headlines = useHeadlines(filters, isHeadline);
  // ジャンルの並びは見出しと同時に取得した時点のもので固定する（useHeadlines 参照）
  // 下端のボタンで既読にした記事は一覧から隠す（グレーのまま残さない）。
  // 既読化はキャッシュを書き換えるだけ（取り直さない）なので、一覧を取り直し始めたら捨てる:
  // 取り直した結果にはサーバの状態がそのまま出る。Undo で未読に戻した記事は隠しから外す
  const [hiddenIds, setHiddenIds] = useState<Set<number>>(() => new Set());
  const [prevFetching, setPrevFetching] = useState(false);
  if (headlines.isFetching !== prevFetching) {
    // 描画中の state 調整（effect で set しない）
    setPrevFetching(headlines.isFetching);
    if (headlines.isFetching) setHiddenIds(new Set());
  }
  const headlineItems = useMemo(
    () => (headlines.data?.items ?? []).filter(h => !hiddenIds.has(h.id)),
    [headlines.data, hiddenIds],
  );
  const headlineGroups = useMemo(
    () => groupHeadlines(headlineItems, headlines.data?.genreTree),
    [headlineItems, headlines.data?.genreTree],
  );
  const headlineAll = useMemo(() => flattenEntries(headlineGroups), [headlineGroups]);
  const headlineUnread = headlineAll.filter(h => !h.is_read).length;
  const markRead = useMarkRead();
  const [headlineFont, setHeadlineFont] = useState<number>(loadHeadlineFont);
  const changeHeadlineFont = useCallback((delta: number) => {
    setHeadlineFont(prev => {
      const next = Math.min(HEADLINE_FONT_MAX, Math.max(HEADLINE_FONT_MIN, prev + delta));
      localStorage.setItem(HEADLINE_FONT_KEY, String(next));
      return next;
    });
  }, []);
  // 「既読にする」の印。末尾のボタンで、印を付けた未読記事だけをまとめて既読にする（印のない記事は未読のまま残る）。
  // 別の絞り込みで付けた印も残すため、スナップショットを取り直しても消さない。
  // 既読になった記事などの古い印が残っても害はない: 件数も送る id も、
  // いまのスナップショットの未読だけから数える（タブを閉じれば消える）
  const [headlineChecked, setHeadlineChecked] = useState<Set<number>>(loadHeadlineChecked);
  const toggleHeadlineCheck = useCallback((id: number) => {
    setHeadlineChecked(prev => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      sessionStorage.setItem(HEADLINE_CHECKED_KEY, JSON.stringify([...next]));
      return next;
    });
  }, []);
  // 話題の「この件を印」: 全員に印があれば全員の印を外し、そうでなければ全員に印を付ける
  const setHeadlineChecks = useCallback((ids: number[], on: boolean) => {
    setHeadlineChecked(prev => {
      const next = new Set(prev);
      for (const id of ids) {
        if (on) next.add(id);
        else next.delete(id);
      }
      sessionStorage.setItem(HEADLINE_CHECKED_KEY, JSON.stringify([...next]));
      return next;
    });
  }, []);
  // 一括既読の対象: 未読で、印のある記事
  const headlineMarkable = useMemo(
    () => headlineAll.filter(h => !h.is_read && headlineChecked.has(h.id)).map(h => h.id),
    [headlineAll, headlineChecked],
  );
  const headlineUnmarked = headlineUnread - headlineMarkable.length;
  // 上部の「すべてチェック / すべて外す」の対象: いまの一覧（スナップショット）の未読すべて
  const headlineUnreadIds = useMemo(
    () => headlineAll.filter(h => !h.is_read).map(h => h.id),
    [headlineAll],
  );
  // 直前の既読化で実際に既読になった id（Undo で未読に戻す）
  const [lastMarked, setLastMarked] = useState<{ ids: number[] } | null>(null);
  // 既読化の失敗。行は太字のまま残るので、気付けるように表示する
  const [markError, setMarkError] = useState(false);

  // When a background refetch removes the selected article (e.g. Unread view
  // after mark-as-read), keep it visible by prepending the pinned copy so
  // prev/next navigation and the floating controls keep working.
  // In the extract-failed view we *want* the row to disappear immediately
  // after retry/skip/delete, so pinning is disabled there.
  const displayArticles = useMemo(() => {
    if (!selectedId) return articles;
    if (isExtractFailedView) return articles;
    const freshVersion = articles.find(a => a.id === selectedId);
    if (freshVersion) {
      pinnedArticleRef.current = freshVersion;
      return articles;
    }
    const pinned = pinnedArticleRef.current;
    if (pinned && pinned.id === selectedId) return [pinned, ...articles];
    return articles;
  }, [articles, selectedId, isExtractFailedView]);

  const navItems: NavItem[] = isHeadline ? headlineAll : displayArticles;

  // Reset scroll on filter/search change, clear pinned article, and auto-select first article
  useEffect(() => {
    listRef.current?.scrollTo(0, 0);
    pinnedArticleRef.current = null;
    setSelectedId(null);
    setLastMarked(null);
    setMarkError(false);
  }, [filters, searchQuery, isHeadline]);

  // 表示中の一覧の件数。見出し表示ではカード用クエリが無効（total は 0）なので見出しの件数を使う
  const viewTotal = isHeadline ? headlineAll.length : total;
  // Report current view total to the parent (used by the mobile header)
  useEffect(() => {
    onTotalChange?.(viewTotal);
  }, [viewTotal, onTotalChange]);

  // Auto-select the first article when the article list loads after a filter change.
  // モバイルでは Reader が画面を覆ってしまうため、ユーザーの明示的なタップまで
  // 自動選択はしない。デスクトップは並列表示なので従来通り先頭を開いて OK。
  useEffect(() => {
    if (selectedId != null) return;
    if (isLoading) return;
    if (typeof window !== 'undefined' && window.innerWidth < 768) return;
    // 見出し表示では自動で開かない（開くと既読になり、見出しを見る前に 1 件消化してしまう）
    if (isHeadline) return;
    if (displayArticles.length > 0) {
      setSelectedId(displayArticles[0].id);
    }
  }, [displayArticles, isLoading, selectedId, isHeadline]);

  // Infinite scroll via IntersectionObserver
  useEffect(() => {
    if (!sentinelRef.current || !hasNextPage || isSearching || isExtractFailedView) return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries[0].isIntersecting && !isFetchingNextPage) fetchNextPage();
      },
      { rootMargin: '200px' }
    );
    observer.observe(sentinelRef.current);
    return () => observer.disconnect();
  }, [hasNextPage, isFetchingNextPage, fetchNextPage, isSearching, isExtractFailedView]);

  // 選択中の記事がリスト内にあればその位置、無ければ (Related saved から
  // ジャンプした等) 飛び元の記事 = anchorId の位置を基準にする。
  // これが無いと currentIndex = -1 のまま hasPrev/hasNext が両方 false になり、
  // モバイルのフリック移動と前後ボタンが復帰不能に無効化される。
  const listIndex = navItems.findIndex(a => a.id === selectedId);
  const anchorIndex = anchorId != null ? navItems.findIndex(a => a.id === anchorId) : -1;
  const isOffList = listIndex < 0 && anchorIndex >= 0;
  const currentIndex = listIndex >= 0 ? listIndex : anchorIndex;
  const hasPrev = isOffList
    ? currentIndex >= 0 && currentIndex < navItems.length
    : currentIndex > 0;
  const hasNext = currentIndex >= 0 && currentIndex < navItems.length - 1;

  // モバイルでは Reader がリストを覆い scrollIntoView も行わないため、
  // 無限スクロールの sentinel が可視化されず fetchNextPage が発火しない。
  // 読み込み済みリストの終端に近づいたら明示的に次ページを取得しないと、
  // 末尾の記事で hasNext = false になりフリックでの前進が止まる。
  useEffect(() => {
    if (isSearching || isExtractFailedView || isHeadline) return;
    if (!hasNextPage || isFetchingNextPage) return;
    if (currentIndex < 0) return;
    if (currentIndex >= navItems.length - NEXT_PAGE_LOOKAHEAD) fetchNextPage();
  }, [
    currentIndex, navItems.length, hasNextPage, isFetchingNextPage,
    fetchNextPage, isSearching, isExtractFailedView, isHeadline,
  ]);

  const goNext = useCallback((idx: number) => {
    const next = idx < navItems.length - 1 ? idx + 1 : idx;
    if (next === -1 && navItems.length > 0) setSelectedId(navItems[0].id);
    else if (navItems[next]) setSelectedId(navItems[next].id);
  }, [navItems]);

  const goPrev = useCallback((idx: number) => {
    const prev = idx > 0 ? idx - 1 : 0;
    if (navItems[prev]) setSelectedId(navItems[prev].id);
  }, [navItems]);

  // 隣接記事をプリフェッチしてナビ時のフラッシュを防ぐ
  useEffect(() => {
    const prefetch = (idx: number) => {
      const a = navItems[idx];
      if (a) queryClient.prefetchQuery({ queryKey: ['article', a.id], queryFn: () => getArticle(a.id) });
    };
    prefetch(currentIndex + 1);
    prefetch(currentIndex - 1);
  }, [currentIndex, navItems, queryClient]);

  // ArticleReader に渡す安定コールバック（pullDistance 変化で再レンダリングさせない）
  // リスト外の記事 (Related saved) を開いている間の「前へ」は、飛び元の記事に戻す。
  const handlePrev = useCallback(() => {
    if (isOffList) {
      const source = navItems[currentIndex];
      if (source) setSelectedId(source.id);
      return;
    }
    goPrev(currentIndex);
  }, [isOffList, navItems, currentIndex, goPrev]);
  const handleNext = useCallback(() => goNext(currentIndex), [goNext, currentIndex]);
  // Related saved のようにリスト外の記事へ飛ぶ場合、飛び元をナビゲーション基準
  // として残す。リスト外 → リスト外の連続ジャンプでも基準を保持する。
  const handleSelect = useCallback((id: number) => {
    setAnchorId(prev => {
      if (navItems.some(a => a.id === id)) return null;
      if (selectedId != null && navItems.some(a => a.id === selectedId)) return selectedId;
      return prev;
    });
    setSelectedId(id);
  }, [navItems, selectedId]);

  // モバイル記事リーダーのプルリフレッシュ
  // スクロールコンテナ自身にネイティブ touch リスナーを張る方式が iOS Safari で最も確実。
  const readerScrollRef = useRef<HTMLDivElement | null>(null);
  const READER_PULL_THRESHOLD = 140;
  const READER_PULL_HOLD_MS = 800;
  const [isReaderPulling, setIsReaderPulling] = useState(false);
  const [readerPullDistance, setReaderPullDistance] = useState(0);
  const [readerPullArmed, setReaderPullArmed] = useState(false);
  const isReaderPullingRef = useRef(false);

  // selectedId 変化のたびに DOM を探してネイティブリスナーを付ける。
  // ArticleReader 側の onTouchStart/End と共存できるよう passive かつ非排他で動かす。
  useEffect(() => {
    if (!selectedId) return;
    // 子の ref が確定するまで一瞬待つ
    let startY: number | null = null;
    let startX = 0;
    let el: HTMLElement | null = null;
    let armed = false;
    let timer: ReturnType<typeof setTimeout> | null = null;

    const reset = () => {
      startY = null;
      armed = false;
      if (timer) { clearTimeout(timer); timer = null; }
      setReaderPullArmed(false);
      setReaderPullDistance(0);
    };

    const onStart = (e: TouchEvent) => {
      // 2 本指以上（ピンチ拡大縮小）はプルとして扱わない
      if (e.touches.length > 1) { reset(); return; }
      if (!el || el.scrollTop > 1) { startY = null; return; }
      startY = e.touches[0].clientY;
      startX = e.touches[0].clientX;
    };
    const onMove = (e: TouchEvent) => {
      if (e.touches.length > 1) { reset(); return; }
      if (startY === null || isReaderPullingRef.current) return;
      const dy = e.touches[0].clientY - startY;
      const dx = e.touches[0].clientX - startX;
      if (Math.abs(dx) > Math.abs(dy)) { reset(); return; }
      setReaderPullDistance(dy > 0 ? Math.min(dy, READER_PULL_THRESHOLD * 1.2) : 0);
      if (dy >= READER_PULL_THRESHOLD) {
        if (!armed && timer === null) {
          timer = setTimeout(() => {
            timer = null;
            armed = true;
            setReaderPullArmed(true);
          }, READER_PULL_HOLD_MS);
        }
      } else {
        if (timer) { clearTimeout(timer); timer = null; }
        armed = false;
        setReaderPullArmed(false);
      }
    };
    const onEnd = () => {
      const fire = armed;
      reset();
      if (fire && !isReaderPullingRef.current) {
        isReaderPullingRef.current = true;
        setIsReaderPulling(true);
        // ページごと読み込み直すので、フラグは戻さない（インジケータは遷移まで出し続ける）
        reloadPage();
      }
    };

    // ArticleReader が DOM に乗ってからリスナーを張る
    const attach = () => {
      el = readerScrollRef.current
        ?? (document.querySelector('[data-reader-scroll]') as HTMLElement | null);
      if (!el) return false;
      el.addEventListener('touchstart', onStart, { passive: true });
      el.addEventListener('touchmove', onMove, { passive: true });
      el.addEventListener('touchend', onEnd, { passive: true });
      el.addEventListener('touchcancel', onEnd, { passive: true });
      return true;
    };
    if (!attach()) {
      // 次フレームで再試行
      const raf = requestAnimationFrame(() => { attach(); });
      return () => {
        cancelAnimationFrame(raf);
        if (el) {
          el.removeEventListener('touchstart', onStart);
          el.removeEventListener('touchmove', onMove);
          el.removeEventListener('touchend', onEnd);
          el.removeEventListener('touchcancel', onEnd);
        }
      };
    }
    return () => {
      if (el) {
        el.removeEventListener('touchstart', onStart);
        el.removeEventListener('touchmove', onMove);
        el.removeEventListener('touchend', onEnd);
        el.removeEventListener('touchcancel', onEnd);
      }
    };
  }, [selectedId, reloadPage]);

  // 見出し表示の既読化（リスト末尾の一括既読・話題の「この件を既読」）。
  // 成功した分だけ Undo の対象にする。失敗は表示して、行を太字のまま残す
  const markHeadlinesRead = useCallback((ids: number[]) => {
    if (ids.length === 0 || markRead.isPending) return;
    setMarkError(false);
    // 押した時点で既読になっていた行（印はなく、グレーで残っているもの）も一緒に隠す。
    // Undo の対象は今回既読にした r.ids だけで、もとから既読だった行は戻さない
    const alreadyRead = headlineAll.filter(h => h.is_read).map(h => h.id);
    markRead.mutate({ ids, isRead: true }, {
      onSuccess: (r) => {
        setLastMarked({ ids: r.ids });
        setHiddenIds(prev => new Set([...prev, ...alreadyRead, ...r.ids]));
      },
      onError: () => setMarkError(true),
    });
  }, [markRead, headlineAll]);

  const undoMarkRead = useCallback(() => {
    if (!lastMarked || markRead.isPending) return;
    markRead.mutate({ ids: lastMarked.ids, isRead: false });
    setHiddenIds(prev => {
      const next = new Set(prev);
      for (const id of lastMarked.ids) next.delete(id);
      return next;
    });
    setLastMarked(null);
  }, [lastMarked, markRead]);

  // 見出し表示の Space / Shift+Space: 一覧を 1 画面ぶん下 / 上へスクロールする（既読にはしない）
  const scrollHeadlineList = useCallback((direction: 1 | -1) => {
    // モバイルでリーダーを開いている間、一覧はリーダーの下に隠れている。何もしない
    if (selectedId != null && window.innerWidth < 768) return;
    const container = listRef.current;
    if (!container) return;
    container.scrollBy({ top: direction * container.clientHeight * SPACE_SCROLL_RATIO, behavior: 'smooth' });
  }, [selectedId]);

  // Keyboard navigation
  const handleKeyDown = useCallback((e: KeyboardEvent) => {
    const target = e.target as HTMLElement;
    if (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.isContentEditable) return;
    // モーダルが開いている間は背後のリストを動かさない（矢印はモーダルのスクロールに使う）
    if (document.body.dataset.modalOpen) return;

    const currentIndex = navItems.findIndex(a => a.id === selectedId);

    switch (e.key) {
      case ' ': {
        // 見出し表示の Space は一覧を 1 画面ぶん下へ、Shift+Space は上へスクロールする。
        // リーダー側の Space スクロールはこのモードでは登録されない（spaceScroll=false）
        if (!isHeadline || e.metaKey || e.ctrlKey || e.altKey) break;
        // フォーカス中のボタンやチェックが Space で押されないよう、既定動作は常に止める
        e.preventDefault();
        scrollHeadlineList(e.shiftKey ? -1 : 1);
        break;
      }
      case 'j':
      case 'ArrowDown': {
        e.preventDefault();
        goNext(currentIndex);
        break;
      }
      case 'k':
      case 'ArrowUp': {
        e.preventDefault();
        goPrev(currentIndex);
        break;
      }
      case 's': {
        if (selectedId != null) {
          const article = navItems.find(a => a.id === selectedId);
          if (article) updateArticle.mutate({ id: article.id, data: { is_saved: !article.is_saved } });
        }
        break;
      }
      case 'o':
      case 'Enter': {
        if (selectedId != null) {
          const article = navItems.find(a => a.id === selectedId);
          if (article) window.open(article.url, '_blank');
        }
        break;
      }
      case '/': {
        e.preventDefault();
        searchRef.current?.focus();
        break;
      }
      case 'r': {
        e.preventDefault();
        reloadPage();
        break;
      }
    }
  }, [navItems, selectedId, updateArticle, queryClient, reloadPage, isHeadline, scrollHeadlineList]);

  useEffect(() => {
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [handleKeyDown]);

  useEffect(() => {
    if (selectedId != null) {
      // On mobile the reader overlay covers the list; skip scrollIntoView to
      // avoid iOS Safari triggering unintended window scroll through the overlay
      if (window.innerWidth < 768) return;
      const el = document.querySelector(`[data-article-id="${selectedId}"]`);
      el?.scrollIntoView({ block: 'nearest' });
    }
  }, [selectedId]);

  const filterBtnClass = (active: boolean) =>
    `px-2 py-1 text-xs rounded ${active ? 'bg-gray-800 text-white dark:bg-gray-200 dark:text-gray-900' : 'bg-gray-100 dark:bg-gray-800 text-gray-600 dark:text-gray-400 hover:bg-gray-200 dark:hover:bg-gray-700'}`;

  return (
    <div className="flex flex-1 min-w-0">
      {/* Article list panel。モバイルは App の固定ヘッダー（pt-12）の分だけ低くしないと、
          下端（見出し表示の状態バー）が画面外に出る */}
      <div
        className={`w-full shrink-0 border-gray-200 dark:border-gray-700 flex flex-col h-[calc(100dvh-3rem)] md:h-screen md:border-r ${
          // 見出しは 1 行ぶんの説明も付くので広めにする。幅は見出し・カード・検索で揃える
          // （検索の入力中や Saved との行き来でペインの幅が跳ねないように）。
          // 中くらいの幅（iPad 縦など）ではリーダーを残すため lg 以上でだけ広げる
          'md:w-96 lg:w-[28rem]'
        }`}
      >
        {/* Toolbar */}
        <div className="p-2 border-b border-gray-200 dark:border-gray-700 space-y-2">
          {isExtractFailedView ? (
            <div className="flex items-center gap-1.5 flex-wrap">
              <span className="text-xs font-semibold text-amber-600 dark:text-amber-400">⚠ 取得失敗</span>
              <span className="text-xs text-gray-400">{total}件</span>
              <div className="flex-1" />
              <button
                onClick={() => {
                  const targets = articles.filter(a => a.extract_status === 'error');
                  if (targets.length === 0) return;
                  if (!confirm(`error の ${targets.length} 件を再試行しますか？`)) return;
                  for (const a of targets) extractAct.mutate({ id: a.id, action: 'retry' });
                }}
                disabled={extractAct.isPending}
                className="text-xs text-blue-500 hover:text-blue-700 disabled:opacity-50"
                title="error を全て再試行"
              >
                error 一括再試行
              </button>
              <button
                onClick={() => {
                  const targets = articles.filter(a => a.extract_status === 'forbidden');
                  if (targets.length === 0) return;
                  if (!confirm(`403 の ${targets.length} 件をスキップしますか？`)) return;
                  for (const a of targets) extractAct.mutate({ id: a.id, action: 'skip' });
                }}
                disabled={extractAct.isPending}
                className="text-xs text-gray-500 hover:text-gray-700 disabled:opacity-50"
                title="403 を全てスキップ (要約のみ)"
              >
                403 一括スキップ
              </button>
              <button
                onClick={() => {
                  const targets = articles.filter(a => a.extract_status === 'not_found');
                  if (targets.length === 0) return;
                  if (!confirm(`404 の ${targets.length} 件を削除しますか？`)) return;
                  for (const a of targets) extractAct.mutate({ id: a.id, action: 'delete' });
                }}
                disabled={extractAct.isPending}
                className="text-xs text-red-500 hover:text-red-700 disabled:opacity-50"
                title="404 を全て削除"
              >
                404 一括削除
              </button>
            </div>
          ) : (
          <>
          <input
            ref={searchRef}
            type="search"
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            placeholder="Search articles... ( / )"
            className="w-full px-2 py-1.5 text-sm border rounded dark:bg-gray-800 dark:border-gray-600"
          />
          <div className="flex items-center gap-1.5 flex-wrap">
            {!filters.recommended && !filters.unrecommended && !filters.is_saved && (
              <>
                <button onClick={() => onFilterChange({ ...filters, is_read: false })} className={filterBtnClass(filters.is_read === false)}>Unread</button>
                <button onClick={() => onFilterChange({ ...filters, is_read: undefined })} className={filterBtnClass(filters.is_read === undefined)}>All</button>
                <button onClick={() => onFilterChange({ ...filters, is_read: true })} className={filterBtnClass(filters.is_read === true)}>Read</button>
              </>
            )}
            {filters.recommended && (
              <>
                <button onClick={() => onFilterChange({ ...filters, sort: undefined, order: undefined })} className={filterBtnClass(!filters.sort || filters.sort === 'score')}>Score</button>
                <button onClick={() => onFilterChange({ ...filters, sort: 'date', order: 'desc' })} className={filterBtnClass(filters.sort === 'date')}>Date</button>
              </>
            )}
            {filters.unrecommended && (
              <>
                <button onClick={() => onFilterChange({ ...filters, sort: 'date', order: 'desc' })} className={filterBtnClass(!filters.order || filters.order === 'desc')}>New</button>
                <button onClick={() => onFilterChange({ ...filters, sort: 'date', order: 'asc' })} className={filterBtnClass(filters.order === 'asc')}>Old</button>
              </>
            )}
            <div className="flex-1" />
            <span className="text-xs text-gray-400">{viewTotal}</span>
            {selectedTag ? (
              <button
                onClick={() => {
                  if (!confirm(`タグ「${selectedTag.name}」を削除しますか？`)) return;
                  bulkDeleteTags.mutate([selectedTag.id], {
                    onSuccess: () => onFilterChange({ ...filters, tag_id: undefined }),
                  });
                }}
                disabled={bulkDeleteTags.isPending}
                className="text-xs text-red-400 hover:text-red-600 disabled:opacity-50"
              >
                #{selectedTag.name} を削除
              </button>
            ) : !isHeadline && !filters.is_saved && !filters.genre && !filters.dismissed && (
              <button onClick={() => markAllRead.mutate({ feed_id: filters.feed_id })} disabled={markAllRead.isPending} className="text-xs text-blue-500 hover:text-blue-700 disabled:opacity-50">
                Mark all read
              </button>
            )}
            {isHeadline && (
              // 見出し一覧では既読化は下端のボタンに一本化した。ここは「既読にする印」を一括で付ける / 外すだけ
              <>
                <button
                  onClick={() => setHeadlineChecks(headlineUnreadIds, true)}
                  onMouseDown={(e) => e.preventDefault()}
                  disabled={headlineUnreadIds.length === 0 || headlineMarkable.length === headlineUnreadIds.length}
                  title="いまの一覧の未読すべてに「既読にする」印を付ける（既読にはならない）"
                  className="text-xs text-blue-500 hover:text-blue-700 disabled:opacity-40"
                >
                  すべてチェック
                </button>
                <button
                  onClick={() => setHeadlineChecks(headlineUnreadIds, false)}
                  onMouseDown={(e) => e.preventDefault()}
                  disabled={headlineMarkable.length === 0}
                  title="いまの一覧の印をすべて外す"
                  className="text-xs text-gray-500 hover:text-gray-700 disabled:opacity-40"
                >
                  すべて外す
                </button>
              </>
            )}
            {filters.genre && !filters.dismissed && (
              <>
                {!isHeadline && (
                <button
                  disabled={isSearching || markAllRead.isPending}
                  title={isSearching ? '検索中は使えません（検索の絞り込みは一括操作に反映されません）' : 'このジャンルの未読をまとめて既読にする'}
                  onClick={() => {
                    if (!confirm(`「${genreLabel}」の未読 ${genreUnreadCount} 件をまとめて既読にしますか？`)) return;
                    markAllRead.mutate({ genre: filters.genre, genre_exact: filters.genre_exact });
                  }}
                  className="text-xs text-blue-500 hover:text-blue-700 disabled:opacity-40"
                >
                  まとめて既読
                </button>
                )}
              </>
            )}
            {filters.dismissed && total > 0 && (
              <button
                disabled={isSearching}
                title={isSearching ? '検索中は使えません（検索結果には非表示以外の記事も混ざります）' : undefined}
                onClick={() => {
                  const ids = displayArticles.map(a => a.id);
                  if (!confirm(`表示中の ${ids.length} 件を元に戻しますか？`)) return;
                  undismiss.mutate({ ids });
                }}
                className="text-xs text-blue-500 hover:text-blue-700 disabled:opacity-40"
              >
                まとめて戻す
              </button>
            )}
          </div>
          {/* Tag filter chips — only in Saved view. Toggles tag_id/untagged while preserving is_saved. */}
          {filters.is_saved && (
            <div className="flex flex-wrap gap-1">
              <button
                onClick={() => onFilterChange({
                  ...filters,
                  tag_id: undefined,
                  untagged: filters.untagged ? undefined : true,
                })}
                className={`px-1.5 py-0.5 rounded text-xs hover:bg-gray-200 dark:hover:bg-gray-800 ${
                  filters.untagged
                    ? 'bg-gray-200 dark:bg-gray-800 font-semibold text-gray-900 dark:text-gray-100'
                    : 'text-gray-500 dark:text-gray-400'
                }`}
              >
                {tagLang === 'ja' ? 'タグなし' : 'Untagged'}
              </button>
              {tags?.map((tag) => (
                <button
                  key={tag.id}
                  onClick={() => onFilterChange({
                    ...filters,
                    untagged: undefined,
                    tag_id: filters.tag_id === tag.id ? undefined : tag.id,
                  })}
                  className={`px-1.5 py-0.5 rounded text-xs hover:bg-gray-200 dark:hover:bg-gray-800 ${
                    filters.tag_id === tag.id
                      ? 'bg-gray-200 dark:bg-gray-800 font-semibold text-gray-900 dark:text-gray-100'
                      : 'text-gray-500 dark:text-gray-400'
                  }`}
                >
                  #{tagLang === 'ja' && tag.name_ja ? tag.name_ja : tag.name}
                </button>
              ))}
            </div>
          )}
          </>
          )}
        </div>

        {/* Pull-to-refresh indicator — pinned above the scrollable list */}
        <div
          className="overflow-hidden transition-all duration-150 flex items-center justify-center bg-white dark:bg-gray-950"
          style={{ height: isPulling ? '36px' : pullDistance > 0 ? `${Math.round(pullDistance * 0.5)}px` : '0px' }}
        >
          {isPulling
            ? <Spinner size="sm" />
            : pullArmed
              ? <span className="text-xs text-blue-400">↑ 離して更新</span>
              : pullDistance >= PULL_THRESHOLD
                ? <span className="text-xs text-gray-400">そのまま保持…</span>
                : <span className="text-xs text-gray-400">↓ 引っ張って更新</span>
          }
        </div>

        {/* Article list */}
        <div
          ref={listRef}
          className="flex-1 overflow-y-auto"
          onTouchStart={handleListTouchStart}
          onTouchMove={handleListTouchMove}
          onTouchEnd={handleListTouchEnd}
          onTouchCancel={handleListTouchEnd}
        >
          {isHeadline ? (
            <>
              {headlines.isLoading && <div className="flex justify-center p-6"><Spinner /></div>}
              {!headlines.isLoading && headlineAll.length === 0 && (
                <p className="p-4 text-sm text-gray-400">No articles found</p>
              )}
              <HeadlineList
                groups={headlineGroups}
                selectedId={selectedId}
                onSelect={setSelectedId}
                checked={headlineChecked}
                onToggleCheck={toggleHeadlineCheck}
                onSetChecks={setHeadlineChecks}
                fontSize={headlineFont}
              />
              {/* 一括既読ボタンは一覧の下端に常に浮かせる（sticky）。押せるのは印のある行だけなので、
                  見ていない行を既読にすることはない（v0.25.x までは末尾にだけあった） */}
              {headlineAll.length > 0 && (
                <div className="sticky bottom-0 z-10 border-t border-gray-200 bg-white/95 p-2 backdrop-blur dark:border-gray-700 dark:bg-gray-950/95">
                  <button
                    type="button"
                    onClick={() => markHeadlinesRead(headlineMarkable)}
                    onMouseDown={(e) => e.preventDefault()}
                    disabled={markRead.isPending || headlineMarkable.length === 0}
                    className="w-full rounded bg-blue-600 px-3 py-2.5 text-sm text-white shadow hover:bg-blue-700 disabled:opacity-50"
                  >
                    {headlineMarkable.length === 0
                      ? '既読にする記事に印を付けてください'
                      : `✓ 印のある ${headlineMarkable.length} 件を既読にする`}
                    {headlineMarkable.length > 0 && headlineUnmarked > 0 && (
                      <span className="ml-1 opacity-80">（印のない {headlineUnmarked} 件は未読のまま）</span>
                    )}
                  </button>
                </div>
              )}
            </>
          ) : (
          <>
          {isLoading && <div className="flex justify-center p-6"><Spinner /></div>}
          {!isLoading && articles.length === 0 && (
            <p className="p-4 text-sm text-gray-400">No articles found</p>
          )}
          {displayArticles.map((article) => (
            <div key={article.id}>
              <ArticleCard
                article={article}
                isSelected={article.id === selectedId}
                onClick={() => setSelectedId(article.id)}
                dimRead={!filters.is_saved}
              />
              {isExtractFailedView && (
                <div className="flex flex-wrap items-center gap-1 px-3 pb-2 -mt-1 bg-white dark:bg-gray-950 border-b border-gray-100 dark:border-gray-800">
                  <ExtractStatusBadge status={article.extract_status} />
                  <div className="flex-1" />
                  <button
                    disabled={extractAct.isPending}
                    onClick={(e) => { e.stopPropagation(); extractAct.mutate({ id: article.id, action: 'retry' }); }}
                    className="text-xs px-2 py-0.5 rounded border border-blue-300 text-blue-600 hover:bg-blue-50 dark:border-blue-700 dark:text-blue-400 dark:hover:bg-blue-900/30 disabled:opacity-50"
                    title="再取得を試みる (一時的障害向け)"
                  >
                    再試行
                  </button>
                  <button
                    disabled={extractAct.isPending}
                    onClick={(e) => { e.stopPropagation(); extractAct.mutate({ id: article.id, action: 'skip' }); }}
                    className="text-xs px-2 py-0.5 rounded border border-gray-300 text-gray-600 hover:bg-gray-50 dark:border-gray-600 dark:text-gray-300 dark:hover:bg-gray-800 disabled:opacity-50"
                    title="本文抽出を諦めて RSS summary から要約する"
                  >
                    要約のみ
                  </button>
                  <button
                    disabled={extractAct.isPending}
                    onClick={(e) => {
                      e.stopPropagation();
                      if (!confirm(`記事を削除しますか？\n${article.title}`)) return;
                      extractAct.mutate({ id: article.id, action: 'delete' });
                    }}
                    className="text-xs px-2 py-0.5 rounded border border-red-300 text-red-600 hover:bg-red-50 dark:border-red-700 dark:text-red-400 dark:hover:bg-red-900/30 disabled:opacity-50"
                    title="DB から削除"
                  >
                    削除
                  </button>
                </div>
              )}
              {article.dismissed_at && (
                <div className="px-3 pb-1 -mt-1">
                  <DismissedBadge dismissedAt={article.dismissed_at} />
                </div>
              )}
            </div>
          ))}
          {(hasNextPage && !isSearching) && (
            <div ref={sentinelRef} className="flex justify-center p-3">
              {isFetchingNextPage ? <Spinner size="sm" /> : <span className="text-xs text-gray-400">Scroll for more</span>}
            </div>
          )}
          </>
          )}
        </div>

        {/* 見出し表示の状態バー（一括既読ボタンは一覧の下端に浮かせてある） */}
        {isHeadline && (
          <div className="shrink-0 p-2 border-t border-gray-200 dark:border-gray-700 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs">
            <span className="text-gray-500 whitespace-nowrap">
              {headlineAll.length > 0 && `${headlineAll.length} 件 · `}
              {headlineUnread === 0 ? 'すべて確認しました' : `未読 ${headlineUnread}`}
              {headlineMarkable.length > 0 && ` · 既読にする印 ${headlineMarkable.length}`}
            </span>
            {markError && <span className="text-red-500 whitespace-nowrap">既読にできませんでした</span>}
            {lastMarked && lastMarked.ids.length > 0 && (
              <button
                type="button"
                onClick={undoMarkRead}
                onMouseDown={(e) => e.preventDefault()}
                disabled={markRead.isPending}
                className="text-blue-500 hover:text-blue-700 whitespace-nowrap disabled:opacity-50"
              >
                元に戻す ({lastMarked.ids.length})
              </button>
            )}
            {headlines.data?.truncated && <span className="text-amber-600 whitespace-nowrap">先頭 2000 件のみ</span>}
            {/* 文字サイズ（この端末だけに保存） */}
            <div className="ml-auto flex shrink-0 items-center gap-1" title={`タイトルの文字サイズ ${headlineFont}px（この端末だけに保存）`}>
              <button
                type="button"
                onClick={() => changeHeadlineFont(-HEADLINE_FONT_STEP)}
                onMouseDown={(e) => e.preventDefault()}
                disabled={headlineFont <= HEADLINE_FONT_MIN}
                aria-label="文字を小さく"
                className="h-7 w-8 rounded bg-gray-100 text-xs hover:bg-gray-200 disabled:opacity-40 dark:bg-gray-800 dark:hover:bg-gray-700"
              >
                A−
              </button>
              <button
                type="button"
                onClick={() => changeHeadlineFont(HEADLINE_FONT_STEP)}
                onMouseDown={(e) => e.preventDefault()}
                disabled={headlineFont >= HEADLINE_FONT_MAX}
                aria-label="文字を大きく"
                className="h-7 w-8 rounded bg-gray-100 text-base hover:bg-gray-200 disabled:opacity-40 dark:bg-gray-800 dark:hover:bg-gray-700"
              >
                A+
              </button>
            </div>
          </div>
        )}
      </div>

      {/* Reader panel */}
      <div className={`flex-1 min-w-0 ${selectedId ? 'fixed inset-0 z-20 bg-white dark:bg-gray-950 md:relative md:z-auto' : 'hidden md:block'}`}>
        {selectedId ? (
          <>
            <div className="md:hidden fixed top-0 left-0 right-0 z-30 h-12 flex items-center gap-1 px-2 bg-white/95 dark:bg-gray-950/95 backdrop-blur border-b border-gray-200 dark:border-gray-700">
              <button
                onClick={() => setSelectedId(null)}
                className="p-1.5 bg-gray-100 dark:bg-gray-800 rounded text-sm shrink-0"
              >
                ← Back
              </button>
              <div className="flex-1" />
              {!filters.recommended && !filters.unrecommended && !filters.is_saved && (
                <>
                  <button onClick={() => onFilterChange({ ...filters, is_read: false })} className={filterBtnClass(filters.is_read === false)}>Unread</button>
                  <button onClick={() => onFilterChange({ ...filters, is_read: undefined })} className={filterBtnClass(filters.is_read === undefined)}>All</button>
                  <button onClick={() => onFilterChange({ ...filters, is_read: true })} className={filterBtnClass(filters.is_read === true)}>Read</button>
                </>
              )}
              {filters.recommended && (
                <>
                  <button onClick={() => onFilterChange({ ...filters, sort: undefined, order: undefined })} className={filterBtnClass(!filters.sort || filters.sort === 'score')}>Score</button>
                  <button onClick={() => onFilterChange({ ...filters, sort: 'date', order: 'desc' })} className={filterBtnClass(filters.sort === 'date')}>Date</button>
                </>
              )}
              {filters.unrecommended && (
                <>
                  <button onClick={() => onFilterChange({ ...filters, sort: 'date', order: 'desc' })} className={filterBtnClass(!filters.order || filters.order === 'desc')}>New</button>
                  <button onClick={() => onFilterChange({ ...filters, sort: 'date', order: 'asc' })} className={filterBtnClass(filters.order === 'asc')}>Old</button>
                </>
              )}
            </div>
            {/* Pull-to-refresh indicator */}
            <div
              className="fixed left-0 right-0 z-30 overflow-hidden transition-all duration-150 flex items-center justify-center bg-white/95 dark:bg-gray-950/95"
              style={{
                top: '48px',
                height: isReaderPulling ? '36px' : readerPullDistance > 0 ? `${Math.round(readerPullDistance * 0.5)}px` : '0px',
              }}
            >
              {isReaderPulling
                ? <Spinner />
                : readerPullArmed
                  ? <span className="text-xs text-blue-400">↑ 離して更新</span>
                  : readerPullDistance >= READER_PULL_THRESHOLD
                    ? <span className="text-xs text-gray-400">そのまま保持…</span>
                    : <span className="text-xs text-gray-400">↓ 引っ張って更新</span>
              }
            </div>
            <ArticleReader
              key={selectedId}
              articleId={selectedId}
              tagLang={tagLang}
              aiAvailable={aiAvailable}
              onPrev={hasPrev ? handlePrev : undefined}
              onNext={hasNext ? handleNext : undefined}
              onBack={() => setSelectedId(null)}
              onSelect={handleSelect}
              scrollRef={readerScrollRef}
              spaceScroll={!isHeadline}
            />
          </>
        ) : (
          <div className="flex items-center justify-center h-full text-gray-400 text-sm">
            <div className="text-center space-y-2">
              <p>Select an article to read</p>
              <p className="text-xs text-gray-500">
                <kbd className="px-1 py-0.5 bg-gray-100 dark:bg-gray-800 rounded text-[10px]">j</kbd>
                <kbd className="px-1 py-0.5 bg-gray-100 dark:bg-gray-800 rounded text-[10px] ml-1">k</kbd>
                {' '}navigate{' '}
                <kbd className="px-1 py-0.5 bg-gray-100 dark:bg-gray-800 rounded text-[10px]">s</kbd>
                {' '}save{' '}
                <kbd className="px-1 py-0.5 bg-gray-100 dark:bg-gray-800 rounded text-[10px]">o</kbd>
                {' '}open{' '}
                <kbd className="px-1 py-0.5 bg-gray-100 dark:bg-gray-800 rounded text-[10px]">/</kbd>
                {' '}search
              </p>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
