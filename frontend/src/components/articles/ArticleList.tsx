import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { useAiStatus, useArticles, useDismiss, useExtractAction, useExtractFailed, useGenreCounts, useHeadlines, useMarkAllRead, useMarkRead, useSearchArticles, useUndismiss, useUpdateArticle } from '../../hooks/useArticles';
import { useTags, useBulkDeleteTags } from '../../hooks/useTags';
import type { Article, ArticleFilters } from '../../types';
import { getArticle } from '../../api/client';
import { ArticleCard } from './ArticleCard';
import { ArticleReader } from './ArticleReader';
import { HeadlineList } from './HeadlineList';
import { groupHeadlines, pageGroups } from './headlineGroups';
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

// 一覧の表示形式（カード / 見出し）を端末ごとに覚えておくキー
const LIST_MODE_KEY = 'snoreader_list_mode';
// PC の見出し表示で、上段（見出し）が画面の高さに占める割合。区切りのドラッグで変え、端末ごとに覚える
const HEADLINE_SPLIT_KEY = 'snoreader_headline_split';
const HEADLINE_SPLIT_DEFAULT = 0.6;
// どちらかが潰れて使えなくならないよう、上段・下段とも最低これだけ残す
const HEADLINE_SPLIT_MIN = 0.2;
const HEADLINE_SPLIT_MAX = 0.85;
// 上段を縮めても、ツールバーとページ送りバーを除いた一覧部分にこれだけは残す（見出し 3〜4 行分）
const HEADLINE_LIST_MIN_PX = 100;

const clampSplit = (v: number) => Math.min(HEADLINE_SPLIT_MAX, Math.max(HEADLINE_SPLIT_MIN, v));

function loadHeadlineSplit(): number {
  const v = Number(localStorage.getItem(HEADLINE_SPLIT_KEY));
  return Number.isFinite(v) && v > 0 ? clampSplit(v) : HEADLINE_SPLIT_DEFAULT;
}
type ListMode = 'card' | 'headline';

// 前後移動・保存・元記事を開く操作に必要な最小限の項目。カードと見出しの両方が満たす
type NavItem = Pick<Article, 'id' | 'url' | 'is_saved'>;

// 見出し表示の 1 ページは「一覧の表示領域に全体が収まる行」。収まる数を測るために
// 一度に描く候補の上限（大きな画面でも 1 ページがこれを超えることはない）
const HEADLINE_PAGE_CANDIDATES = 60;
// 行の下端が表示領域の下端をこれ以下だけはみ出しても収まったとみなす（小数の丸め誤差）
const FIT_TOLERANCE_PX = 0.5;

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
  const [listMode, setListMode] = useState<ListMode>(
    () => (localStorage.getItem(LIST_MODE_KEY) === 'headline' ? 'headline' : 'card'),
  );
  const [headlineSplit, setHeadlineSplit] = useState(loadHeadlineSplit);
  const listPaneRef = useRef<HTMLDivElement>(null);
  // 区切りのドラッグ。上段の高さが変わると一覧の ResizeObserver が件数を測り直す
  const handleSplitPointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    e.preventDefault();
    const handle = e.currentTarget;
    handle.setPointerCapture(e.pointerId);
    const pane = listPaneRef.current;
    const top = pane?.getBoundingClientRect().top ?? 0;
    // ツールバーとページ送りバーの高さ。上段をこれ以下に縮めると見出しが 1 行も収まらない
    const chrome = pane && listRef.current ? pane.offsetHeight - listRef.current.clientHeight : 0;
    let latest = headlineSplit;
    const onMove = (ev: PointerEvent) => {
      const minFrac = (top + chrome + HEADLINE_LIST_MIN_PX) / window.innerHeight;
      latest = clampSplit(Math.max(minFrac, (ev.clientY - top) / window.innerHeight));
      setHeadlineSplit(latest);
    };
    const onUp = () => {
      handle.removeEventListener('pointermove', onMove);
      handle.removeEventListener('pointerup', onUp);
      handle.removeEventListener('pointercancel', onUp);
      localStorage.setItem(HEADLINE_SPLIT_KEY, String(latest));
    };
    handle.addEventListener('pointermove', onMove);
    handle.addEventListener('pointerup', onUp);
    handle.addEventListener('pointercancel', onUp);
  };
  const resetHeadlineSplit = () => {
    setHeadlineSplit(HEADLINE_SPLIT_DEFAULT);
    localStorage.removeItem(HEADLINE_SPLIT_KEY);
  };
  const changeListMode = (mode: ListMode) => {
    setListMode(mode);
    localStorage.setItem(LIST_MODE_KEY, mode);
    // 見出し表示に入り直したら、前回のスナップショットではなく最新の未読を出す
    if (mode === 'headline') queryClient.invalidateQueries({ queryKey: ['headlines'] });
  };
  const searchRef = useRef<HTMLInputElement>(null);
  const sentinelRef = useRef<HTMLDivElement>(null);
  const listRef = useRef<HTMLDivElement>(null);
  // Keeps the selected article visible across background refetches (e.g. in Unread view)
  const pinnedArticleRef = useRef<Article | null>(null);

  const isExtractFailedView = !!filters.extract_failed;
  const isUnreadView = filters.is_read === false && !isExtractFailedView;
  const isSearching = searchQuery.length > 0;
  // 見出しスキャン表示は通常の一覧だけで使う（推薦・保存・非表示・取得失敗・検索中はカード）
  const headlineAvailable = !filters.recommended && !filters.unrecommended && !filters.is_saved
    && !filters.dismissed && !isExtractFailedView && !isSearching;
  const isHeadline = listMode === 'headline' && headlineAvailable;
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
  const dismiss = useDismiss();
  const undismiss = useUndismiss();
  const updateArticle = useUpdateArticle();
  const { data: aiStatus } = useAiStatus();
  const aiAvailable = aiStatus?.available ?? false;
  const { data: tags } = useTags();
  const bulkDeleteTags = useBulkDeleteTags();
  const { data: genreCounts } = useGenreCounts();
  // 一括操作の直後に「N 件を非表示にしました [元に戻す]」を出すための状態。
  // Undo は「直前の操作」だけを取り消すべきなので、genre 再指定ではなく
  // API が返した対象 ids で戻す（そのジャンルの他の非表示記事を巻き込まないため）。
  // フィルタ変更時にクリアする（下の useEffect）
  const [lastDismissed, setLastDismissed] = useState<{ ids: number[]; count: number } | null>(null);

  const selectedTag = filters.tag_id != null ? tags?.find(t => t.id === filters.tag_id) : null;
  // 一括操作ボタンの確認件数・表示名は、現在のビューの total ではなく
  // 「そのジャンルの未読件数」（= mark-all-read / dismiss が実際に処理する件数）から取る。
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
  const headlineGroups = useMemo(
    () => groupHeadlines(headlines.data?.items ?? [], headlines.data?.genreTree),
    [headlines.data],
  );
  const headlineAll = useMemo(() => headlineGroups.flatMap(g => g.items), [headlineGroups]);
  const headlineUnread = headlineAll.filter(h => !h.is_read).length;
  // ページは「先頭の行の位置」と「表示領域に収まった行数」で表す。行数は画面の大きさと
  // タイトルの折り返しで変わるので、候補を描いてから測って決める（null は測定待ち）。
  // ページごとに件数が違うため、前のページへ戻れるよう各ページの先頭位置を積んでおく
  const [headlineStart, setHeadlineStart] = useState(0);
  const [headlineFit, setHeadlineFit] = useState<number | null>(null);
  const [headlineHistory, setHeadlineHistory] = useState<number[]>([]);
  const headlinePageGroups = useMemo(
    () => pageGroups(headlineGroups, headlineStart, headlineFit ?? HEADLINE_PAGE_CANDIDATES),
    [headlineGroups, headlineStart, headlineFit],
  );
  const headlineNav = useMemo(() => headlinePageGroups.flatMap(g => g.items), [headlinePageGroups]);
  const isLastHeadlinePage = headlineStart + headlineNav.length >= headlineAll.length;
  const goToHeadlinePage = useCallback((start: number, history: number[]) => {
    setHeadlineStart(start);
    setHeadlineHistory(history);
    setHeadlineFit(null);
  }, []);
  const markRead = useMarkRead();
  // 直前のページ送りで既読にした id と、そのページの位置（Undo で未読に戻し、そのページへ戻る）
  const [lastMarked, setLastMarked] = useState<{ ids: number[]; start: number; history: number[] } | null>(null);
  // 既読化の失敗。行は太字のまま残るが、ページを進めないので気付けるように表示する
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

  const navItems: NavItem[] = isHeadline ? headlineNav : displayArticles;

  // Reset scroll on filter/search change, clear pinned article, and auto-select first article
  useEffect(() => {
    listRef.current?.scrollTo(0, 0);
    pinnedArticleRef.current = null;
    setSelectedId(null);
    setLastDismissed(null);
    setLastMarked(null);
    setMarkError(false);
    goToHeadlinePage(0, []);
  }, [filters, searchQuery, isHeadline, goToHeadlinePage]);

  // 見出しのページに収まる行数を測る。候補を描いた直後（描画前）に、表示領域へ全体が
  // 収まった先頭からの行数をページの件数にする。はみ出す行はページに入れない
  // （見ていない見出しを既読にしないため）。行が 1 つも収まらないほど狭いときは 1 行にする
  useLayoutEffect(() => {
    if (!isHeadline || headlineFit != null) return;
    const container = listRef.current;
    if (!container || headlineAll.length === 0) return;
    const bottom = container.getBoundingClientRect().bottom + FIT_TOLERANCE_PX;
    const rows = Array.from(container.querySelectorAll<HTMLElement>('[data-article-id]'));
    let fit = 0;
    while (fit < rows.length && rows[fit].getBoundingClientRect().bottom <= bottom) fit++;
    setHeadlineFit(Math.max(1, fit));
  }, [isHeadline, headlineFit, headlineAll, headlineStart]);

  // 画面の大きさ（回転・ウィンドウの変更・下のバーの高さ）が変わったら測り直す
  useEffect(() => {
    const container = listRef.current;
    if (!isHeadline || !container) return;
    let lastHeight = container.clientHeight;
    const observer = new ResizeObserver(() => {
      if (container.clientHeight === lastHeight) return;
      lastHeight = container.clientHeight;
      setHeadlineFit(null);
    });
    observer.observe(container);
    return () => observer.disconnect();
  }, [isHeadline]);

  // Report current view total to the parent (used by the mobile header)
  useEffect(() => {
    onTotalChange?.(total);
  }, [total, onTotalChange]);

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

  // 見出し表示のページ送り。今のページ（画面に収まった行）の未読を既読にしてから次のページへ進む。
  // 既読化が成功してから進める: 失敗したまま進むと、未読のまま残った行に気付けない
  const advancePage = useCallback(() => {
    // モバイルでリーダーを開いている間、一覧はリーダーの下に隠れている。外付けキーボードの
    // Space で見ていないページを既読にしないよう、何もしない
    if (selectedId != null && window.innerWidth < 768) return;
    // 件数の測定前（候補を描いている最中）は、収まっていない行まで含むので進めない
    if (markRead.isPending || headlineFit == null) return;
    const start = headlineStart;
    const history = headlineHistory;
    const nextStart = start + headlineNav.length;
    const goNextPage = () => {
      if (nextStart < headlineAll.length) goToHeadlinePage(nextStart, [...history, start]);
    };
    const ids = headlineNav.filter(h => !h.is_read).map(h => h.id);
    setMarkError(false);
    if (ids.length === 0) {
      goNextPage();
      return;
    }
    markRead.mutate({ ids, isRead: true }, {
      onSuccess: (r) => {
        setLastMarked({ ids: r.ids, start, history });
        goNextPage();
      },
      onError: () => setMarkError(true),
    });
  }, [markRead, selectedId, headlineFit, headlineStart, headlineHistory, headlineNav, headlineAll.length, goToHeadlinePage]);

  // 既読にせず前のページへ戻る（Shift+Space）
  const prevHeadlinePage = useCallback(() => {
    if (headlineHistory.length === 0) return;
    goToHeadlinePage(headlineHistory[headlineHistory.length - 1], headlineHistory.slice(0, -1));
  }, [headlineHistory, goToHeadlinePage]);

  const undoMarkRead = useCallback(() => {
    if (!lastMarked || markRead.isPending) return;
    markRead.mutate({ ids: lastMarked.ids, isRead: false });
    goToHeadlinePage(lastMarked.start, lastMarked.history);
    setLastMarked(null);
  }, [lastMarked, markRead, goToHeadlinePage]);

  // Keyboard navigation
  const handleKeyDown = useCallback((e: KeyboardEvent) => {
    const target = e.target as HTMLElement;
    if (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.isContentEditable) return;
    // モーダルが開いている間は背後のリストを動かさない（矢印はモーダルのスクロールに使う）
    if (document.body.dataset.modalOpen) return;

    const currentIndex = navItems.findIndex(a => a.id === selectedId);

    switch (e.key) {
      case ' ': {
        // 見出し表示の Space は「このページを既読にして次のページへ」、Shift+Space は前のページへ。
        // リーダー側の Space スクロールはこのモードでは登録されない（spaceScroll=false）
        if (!isHeadline || e.metaKey || e.ctrlKey || e.altKey) break;
        // フォーカス中のボタンが Space で押されてページが二重に進まないよう、既定動作は常に止める
        e.preventDefault();
        // 押しっぱなしのキーリピート（毎秒 30 回ほど）でページを次々に既読にしないよう、
        // 1 回の押下で 1 ページだけ進め、前の既読化の応答待ちの間も進めない
        if (e.repeat || markRead.isPending) break;
        if (e.shiftKey) prevHeadlinePage();
        else advancePage();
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
  }, [navItems, selectedId, updateArticle, queryClient, reloadPage, isHeadline, advancePage, prevHeadlinePage, markRead.isPending]);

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
    // PC の見出し表示は上下分割（見出しは横に長いので一覧を上に全幅で、リーダーを下に置く）
    <div className={`flex flex-1 min-w-0 ${isHeadline ? 'md:flex-col md:h-screen' : ''}`}>
      {/* Article list panel。モバイルは App の固定ヘッダー（pt-12）の分だけ低くしないと、
          下端（見出し表示のページ送りバー）が画面外に出る */}
      <div
        ref={listPaneRef}
        style={{ '--headline-split': `${headlineSplit * 100}vh` } as React.CSSProperties}
        className={`w-full shrink-0 border-gray-200 dark:border-gray-700 flex flex-col h-[calc(100dvh-3rem)] ${
          isHeadline ? 'md:h-[var(--headline-split)]' : 'md:w-96 md:h-screen md:border-r'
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
            {headlineAvailable && (
              <>
                <span className="mx-0.5 text-gray-300 dark:text-gray-600">|</span>
                <button onClick={() => changeListMode('card')} className={filterBtnClass(listMode === 'card')}>カード</button>
                <button onClick={() => changeListMode('headline')} className={filterBtnClass(listMode === 'headline')}>見出し</button>
              </>
            )}
            <div className="flex-1" />
            <span className="text-xs text-gray-400">{isHeadline ? headlineAll.length : total}</span>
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
            ) : !filters.is_saved && !filters.genre && !filters.dismissed && (
              <button onClick={() => markAllRead.mutate({ feed_id: filters.feed_id })} disabled={markAllRead.isPending} className="text-xs text-blue-500 hover:text-blue-700 disabled:opacity-50">
                Mark all read
              </button>
            )}
            {filters.genre && !filters.dismissed && (
              <>
                <button
                  disabled={isSearching || dismiss.isPending || markAllRead.isPending}
                  title={isSearching ? '検索中は使えません（検索の絞り込みは一括操作に反映されません）' : 'このジャンルの未読をまとめて既読にする'}
                  onClick={() => {
                    if (!confirm(`「${genreLabel}」の未読 ${genreUnreadCount} 件をまとめて既読にしますか？`)) return;
                    markAllRead.mutate({ genre: filters.genre, genre_exact: filters.genre_exact });
                  }}
                  className="text-xs text-blue-500 hover:text-blue-700 disabled:opacity-40"
                >
                  まとめて既読
                </button>
                <button
                  disabled={isSearching || dismiss.isPending || markAllRead.isPending}
                  title={isSearching ? '検索中は使えません（検索の絞り込みは一括操作に反映されません）' : 'このジャンルの未読を一覧から外す（削除はされません）'}
                  onClick={() => {
                    if (!confirm(`「${genreLabel}」の未読 ${genreUnreadCount} 件を非表示にしますか？\n削除はされません。「非表示にした記事」から戻せます。`)) return;
                    dismiss.mutate({ genre: filters.genre, genre_exact: filters.genre_exact }, {
                      onSuccess: (r) => setLastDismissed({ ids: r.ids, count: r.dismissed }),
                    });
                  }}
                  className="text-xs text-gray-500 hover:text-gray-700 disabled:opacity-40"
                >
                  まとめて非表示
                </button>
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
          {lastDismissed && (
            <div className="px-2 py-1 flex items-center gap-2 text-xs bg-gray-100 dark:bg-gray-800 rounded">
              <span>{lastDismissed.count} 件を非表示にしました</span>
              <button
                onClick={() => {
                  undismiss.mutate({ ids: lastDismissed.ids });
                  setLastDismissed(null);
                }}
                className="text-blue-500 hover:text-blue-700"
              >
                元に戻す
              </button>
            </div>
          )}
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
              <HeadlineList groups={headlinePageGroups} selectedId={selectedId} onSelect={setSelectedId} />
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

        {/* 見出し表示のページ送りバー */}
        {isHeadline && (
          <div className="shrink-0 p-2 border-t border-gray-200 dark:border-gray-700 flex items-center gap-2 text-xs">
            <button
              type="button"
              onClick={prevHeadlinePage}
              // クリックでフォーカスを取らない（取ると次の Space でボタンも押されて二重に動く）
              onMouseDown={(e) => e.preventDefault()}
              disabled={headlineHistory.length === 0}
              className="px-2 py-2 rounded bg-gray-100 dark:bg-gray-800 hover:bg-gray-200 dark:hover:bg-gray-700 disabled:opacity-40"
              title="前のページ（Shift+Space）"
            >
              ←
            </button>
            <button
              type="button"
              onClick={advancePage}
              onMouseDown={(e) => e.preventDefault()}
              disabled={markRead.isPending}
              className="flex-1 px-3 py-2 rounded bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-50"
            >
              ✓ このページを既読にして{isLastHeadlinePage ? '終える' : '次へ'} <span className="opacity-70">(Space)</span>
            </button>
            <span className="text-gray-500 whitespace-nowrap">
              {headlineAll.length > 0 && `${headlineStart + 1}–${headlineStart + headlineNav.length} / ${headlineAll.length} · `}
              {headlineUnread === 0 ? 'すべて確認しました' : `未読 ${headlineUnread}`}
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
          </div>
        )}
      </div>

      {/* PC の見出し表示の上下の区切り。ドラッグで高さを変え、ダブルクリックで既定に戻す */}
      {isHeadline && (
        <div
          role="separator"
          aria-orientation="horizontal"
          title="ドラッグで見出しと本文の高さを変更（ダブルクリックで戻す）"
          onPointerDown={handleSplitPointerDown}
          onDoubleClick={resetHeadlineSplit}
          className="hidden md:block shrink-0 h-1.5 cursor-row-resize touch-none bg-gray-200 dark:bg-gray-700 hover:bg-blue-400 active:bg-blue-500"
        />
      )}

      {/* Reader panel */}
      <div className={`flex-1 min-w-0 ${isHeadline ? 'md:min-h-0' : ''} ${selectedId ? 'fixed inset-0 z-20 bg-white dark:bg-gray-950 md:relative md:z-auto' : 'hidden md:block'}`}>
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
              onSelect={handleSelect}
              scrollRef={readerScrollRef}
              spaceScroll={!isHeadline}
              fillParent={isHeadline}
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
