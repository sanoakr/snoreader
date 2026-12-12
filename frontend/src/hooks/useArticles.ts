import { useInfiniteQuery, useMutation, useQuery, useQueryClient, type InfiniteData } from '@tanstack/react-query';
import * as api from '../api/client';
import type { Article, ArticleDetail, ArticleFilters, ChatMessage, ExtractAction, GenreCount, HeadlinesResponse, PaginatedArticles } from '../types';

const ARTICLES_LIMIT = 50;

export function useArticles(filters: ArticleFilters, freezeList = false, enabled = true) {
  return useInfiniteQuery({
    enabled,
    queryKey: ['articles', filters],
    queryFn: ({ pageParam = 0 }) => api.getArticles(filters, pageParam as number, ARTICLES_LIMIT),
    initialPageParam: 0,
    getNextPageParam: (lastPage, allPages) => {
      const loaded = allPages.reduce((s, p) => s + p.items.length, 0);
      return loaded < lastPage.total ? loaded : undefined;
    },
    refetchInterval: freezeList ? false : 60_000,
    staleTime: freezeList ? Infinity : undefined,
    refetchOnMount: freezeList ? false : true,
  });
}

/** 見出し一覧と、取得時点のジャンル並び（GET /articles/genres）の組 */
export type HeadlineSnapshot = HeadlinesResponse & { genreTree: GenreCount[] };

/**
 * 見出しスキャン表示のデータ。開いている間は再取得しない固定スナップショットにする
 * （既読にした行が消えたり並びが変わったりすると、どこまで確認したか分からなくなるため）。
 * 状態の変化は各ミューテーションが setQueriesData でこのキャッシュへ書き込む
 */
export function useHeadlines(filters: ArticleFilters, enabled: boolean) {
  return useQuery({
    queryKey: ['headlines', filters],
    // ジャンルの並びも同じ時点のものを一緒に取って固定する。件数は既読化のたびに変わり、
    // 0 件になったジャンルの行が「その他」へ移って一覧が組み変わってしまうため
    queryFn: async (): Promise<HeadlineSnapshot> => {
      const [headlines, genreTree] = await Promise.all([api.getHeadlines(filters), api.getGenreCounts()]);
      return { ...headlines, genreTree };
    },
    enabled,
    staleTime: Infinity,
    // 別の絞り込みへ移ったら古いスナップショットは捨てる（戻ったときに最新を取り直す）
    gcTime: 0,
    refetchOnMount: false,
    refetchOnWindowFocus: false,
  });
}

/** 見出し・カード両方のキャッシュ上で、指定 id の記事に部分的な変更を当てる */
function patchArticleCaches(
  qc: ReturnType<typeof useQueryClient>,
  ids: Set<number>,
  patch: { is_read?: boolean; is_saved?: boolean },
) {
  qc.setQueriesData<HeadlinesResponse>({ queryKey: ['headlines'] }, (old) =>
    old ? { ...old, items: old.items.map(h => ids.has(h.id) ? { ...h, ...patch } : h) } : old,
  );
  qc.setQueriesData<InfiniteData<PaginatedArticles>>({ queryKey: ['articles'] }, (old) =>
    old ? {
      ...old,
      pages: old.pages.map(page => ({
        ...page,
        items: page.items.map(a => ids.has(a.id) ? { ...a, ...patch } : a),
      })),
    } : old,
  );
}

export function useMarkRead() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ ids, isRead }: { ids: number[]; isRead: boolean }) => api.markRead(ids, isRead),
    onSuccess: (result, { isRead }) => {
      patchArticleCaches(qc, new Set(result.ids), { is_read: isRead });
      for (const id of result.ids) {
        qc.setQueryData<ArticleDetail>(['article', id], (old) => old ? { ...old, is_read: isRead } : old);
      }
      qc.invalidateQueries({ queryKey: ['feeds'] });
      qc.invalidateQueries({ queryKey: ['genre-counts'] });
      qc.invalidateQueries({ queryKey: ['recommended-count'] });
      qc.invalidateQueries({ queryKey: ['unrecommended-count'] });
    },
  });
}

export function useUpdateArticle() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, data }: { id: number; data: { is_read?: boolean; is_saved?: boolean } }) =>
      api.updateArticle(id, data),
    onSuccess: (result, { id }) => {
      // Update article in-place so it stays visible until the user navigates away
      qc.setQueriesData<InfiniteData<PaginatedArticles>>(
        { queryKey: ['articles'] },
        (old) => {
          if (!old) return old;
          return {
            ...old,
            pages: old.pages.map(page => ({
              ...page,
              items: page.items.map(a => a.id === id ? { ...a, ...result } : a),
            })),
          };
        },
      );
      // 見出しスキャン表示の行も、リーダーで開いて既読になった時点で薄くする
      qc.setQueriesData<HeadlinesResponse>({ queryKey: ['headlines'] }, (old) =>
        old ? {
          ...old,
          items: old.items.map(h => h.id === id ? { ...h, is_read: result.is_read, is_saved: result.is_saved } : h),
        } : old,
      );
      qc.invalidateQueries({ queryKey: ['feeds'] });
      qc.invalidateQueries({ queryKey: ['recommended-count'] });
      qc.invalidateQueries({ queryKey: ['unrecommended-count'] });
      qc.invalidateQueries({ queryKey: ['saved-count'] });
      // ジャンル件数は「未読 かつ 未保存 かつ 未 dismiss」の集計なので、
      // 既読化・保存トグルのどちらでも変化する
      qc.invalidateQueries({ queryKey: ['genre-counts'] });
      // invalidate ではなく in-place マージ — リフェッチによる再レンダリングを避ける
      qc.setQueryData<ArticleDetail>(['article', id], (old) =>
        old ? { ...old, ...result } : old,
      );
    },
  });
}

export function useMarkAllRead() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: { feed_id?: number; genre?: string; genre_exact?: boolean } = {}) => api.markAllRead(body),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['articles'] });
      qc.invalidateQueries({ queryKey: ['headlines'] });
      qc.invalidateQueries({ queryKey: ['feeds'] });
      qc.invalidateQueries({ queryKey: ['recommended-count'] });
      qc.invalidateQueries({ queryKey: ['unrecommended-count'] });
      qc.invalidateQueries({ queryKey: ['genre-counts'] });
    },
  });
}


export function useSummarizeArticle() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) => api.summarizeArticle(id),
    onSuccess: (data) => {
      qc.setQueryData(['article', data.id], data);
    },
  });
}

export function useExtractContent() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) => api.extractArticleContent(id),
    onSuccess: (data) => {
      qc.setQueryData(['article', data.id], data);
    },
  });
}

export function useRelatedArticles(id: number | null, limit = 3) {
  return useQuery({
    queryKey: ['related', id, limit],
    queryFn: () => api.getRelatedArticles(id as number, limit),
    enabled: id != null,
    staleTime: 60_000,
  });
}

export function useSuggestTags() {
  return useMutation({
    mutationFn: (id: number) => api.suggestTags(id),
  });
}

export function useChatWithArticle() {
  return useMutation({
    mutationFn: ({ id, message, history, forceWebSearch }: { id: number; message: string; history: ChatMessage[]; forceWebSearch?: boolean }) =>
      api.chatWithArticle(id, message, history, forceWebSearch),
  });
}

/** キャッシュ済みの質問候補だけを引く。未生成なら questions は空配列で返る */
export function useChatSuggestions(articleId: number) {
  return useQuery({
    queryKey: ['chat-suggestions', articleId],
    queryFn: () => api.getChatSuggestions(articleId),
    staleTime: Infinity,
  });
}

/** 明示操作で候補を生成し、同じクエリキーへ直接書き戻す */
export function useGenerateChatSuggestions() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) => api.getChatSuggestions(id, true),
    onSuccess: (result, id) => {
      qc.setQueryData(['chat-suggestions', id], result);
    },
  });
}

/**
 * 会話を踏まえた次の候補。記事単位のキャッシュ（['chat-suggestions', id]）は
 * 開いた直後の候補用なので、ここでは書き戻さず呼び出し側の state に載せる
 */
export function useRefreshChatSuggestions() {
  return useMutation({
    mutationFn: ({ id, history }: { id: number; history: ChatMessage[] }) =>
      api.refreshChatSuggestions(id, history),
  });
}

export function useAiStatus() {
  return useQuery({
    queryKey: ['ai-status'],
    queryFn: api.getAiStatus,
    staleTime: 10_000,
    refetchInterval: (query) => (query.state.data?.running ? 10_000 : 30_000),
  });
}

export function useRecommendedCount() {
  return useQuery({
    queryKey: ['recommended-count'],
    queryFn: () => api.getArticles({ recommended: true }, 0, 1).then(r => r.total),
    staleTime: 60_000,
  });
}

export function useUnrecommendedCount() {
  return useQuery({
    queryKey: ['unrecommended-count'],
    queryFn: () => api.getArticles({ unrecommended: true }, 0, 1).then(r => r.total),
    staleTime: 60_000,
  });
}

export function useSavedCount() {
  return useQuery({
    queryKey: ['saved-count'],
    queryFn: () => api.getArticles({ is_saved: true }, 0, 1).then(r => r.total),
    staleTime: 60_000,
  });
}

export function useSearchArticles(q: string, filters: { feed_id?: number; is_saved?: boolean } = {}, offset = 0) {
  return useQuery({
    queryKey: ['search', q, filters, offset],
    queryFn: () => api.searchArticles(q, filters, offset),
    enabled: q.length > 0,
  });
}

export function useExtractFailed() {
  return useQuery({
    queryKey: ['extract-failed'],
    queryFn: api.listExtractFailed,
    staleTime: 30_000,
  });
}

export function useGenreCounts() {
  return useQuery({
    queryKey: ['genre-counts'],
    queryFn: api.getGenreCounts,
    staleTime: 30_000,
  });
}

// 一括操作は影響範囲が広いので、既存の in-place マージではなく invalidate する
function useInvalidateAfterBulk() {
  const qc = useQueryClient();
  return () => {
    qc.invalidateQueries({ queryKey: ['articles'] });
    // 見出し表示のスナップショットも取り直す。残すと非表示にした行が未読（太字）のまま残り、
    // mark-read は非表示記事を飛ばすので、その行は二度と既読にならない
    qc.invalidateQueries({ queryKey: ['headlines'] });
    qc.invalidateQueries({ queryKey: ['genre-counts'] });
    qc.invalidateQueries({ queryKey: ['feeds'] });
    qc.invalidateQueries({ queryKey: ['recommended-count'] });
    qc.invalidateQueries({ queryKey: ['unrecommended-count'] });
  };
}

export function useDismiss() {
  const invalidate = useInvalidateAfterBulk();
  return useMutation({
    mutationFn: (body: { genre?: string; genre_exact?: boolean; ids?: number[] }) => api.dismissArticles(body),
    onSuccess: invalidate,
  });
}

export function useUndismiss() {
  const invalidate = useInvalidateAfterBulk();
  return useMutation({
    mutationFn: (body: { genre?: string; ids?: number[] }) => api.undismissArticles(body),
    onSuccess: invalidate,
  });
}

export function useExtractAction() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, action }: { id: number; action: ExtractAction }) =>
      api.extractAction(id, action),
    // Optimistically drop the row so the center-pane list updates instantly
    // after retry / skip / delete — otherwise the top item stays visible until
    // the invalidation refetch lands.
    onMutate: async ({ id }) => {
      await qc.cancelQueries({ queryKey: ['extract-failed'] });
      const previous = qc.getQueryData<Article[]>(['extract-failed']);
      qc.setQueryData<Article[]>(['extract-failed'], (old) =>
        old ? old.filter(a => a.id !== id) : old,
      );
      return { previous };
    },
    onError: (_err, _vars, ctx) => {
      if (ctx?.previous) qc.setQueryData(['extract-failed'], ctx.previous);
    },
    onSettled: () => {
      qc.invalidateQueries({ queryKey: ['extract-failed'] });
      qc.invalidateQueries({ queryKey: ['articles'] });
      qc.invalidateQueries({ queryKey: ['ai-status'] });
    },
  });
}
