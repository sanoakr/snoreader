"""Pydantic schemas for API request/response."""

from typing import Literal

from pydantic import BaseModel, Field, HttpUrl, field_validator


# --- Tag ---

class TagOut(BaseModel):
    id: int
    name: str
    name_ja: str | None = None

    model_config = {"from_attributes": True}


class TagCreate(BaseModel):
    name: str
    name_ja: str | None = None


class TagSuggestion(BaseModel):
    name: str
    name_ja: str | None = None


class TagUpdate(BaseModel):
    name: str


class BulkDeleteTagsRequest(BaseModel):
    tag_ids: list[int]


# --- Feed ---

class FeedCreate(BaseModel):
    url: HttpUrl


# まとめ表示の窓の長さ。窓は JST の 0 時起点で並べるので、24 を割り切れる値だけ許す
_ALLOWED_DIGEST_HOURS = frozenset({1, 2, 3, 4, 6, 8, 12, 24})


class FeedUpdate(BaseModel):
    title: str | None = None
    fetch_interval_minutes: int | None = None
    # 省略 = 変更しない、null = まとめ表示を止める（router は model_fields_set で区別する）
    digest_interval_hours: int | None = None

    @field_validator("digest_interval_hours")
    @classmethod
    def _check_digest_hours(cls, v: int | None) -> int | None:
        if v is not None and v not in _ALLOWED_DIGEST_HOURS:
            raise ValueError(f"digest_interval_hours must be one of {sorted(_ALLOWED_DIGEST_HOURS)}")
        return v


class FeedOut(BaseModel):
    id: int
    url: str
    title: str | None
    site_url: str | None
    description: str | None
    favicon_url: str | None
    fetch_interval_minutes: int
    digest_interval_hours: int | None = None
    last_fetched_at: str | None
    error_count: int
    created_at: str
    unread_count: int = 0

    model_config = {"from_attributes": True}


# --- Article ---

class ArticleOut(BaseModel):
    id: int
    feed_id: int
    guid: str
    url: str
    title: str
    summary: str
    image_url: str | None
    author: str | None
    published_at: str | None
    is_read: bool
    is_saved: bool
    feed_title: str | None = None
    rec_score: float | None = None
    extract_status: str | None = None
    dismissed_at: str | None = None

    model_config = {"from_attributes": True}


class ExtractActionRequest(BaseModel):
    action: Literal["retry", "skip", "delete"]


class ArticleDetail(ArticleOut):
    content: str | None
    fetched_at: str
    read_at: str | None
    saved_at: str | None
    ai_summary: str | None
    tags: list[TagOut] = []


class ArticleUpdate(BaseModel):
    is_read: bool | None = None
    is_saved: bool | None = None


class MarkAllReadRequest(BaseModel):
    feed_id: int | None = None
    genre: str | None = None
    # True にすると子ジャンルを含めず、その genre 直下の記事だけを対象にする
    genre_exact: bool = False


class DismissRequest(BaseModel):
    genre: str | None = None
    ids: list[int] | None = None
    # True にすると子ジャンルを含めず、その genre 直下の記事だけを対象にする
    genre_exact: bool = False


class DedupRequest(BaseModel):
    dry_run: bool = False


class DedupResponse(BaseModel):
    duplicate_groups: int
    deleted: int
    dry_run: bool


# --- Exclude patterns ---

class ExcludePatternCreate(BaseModel):
    pattern: str


class ExcludePatternOut(BaseModel):
    id: int
    pattern: str
    created_at: str
    purged: int = 0

    model_config = {"from_attributes": True}


class GenreCountOut(BaseModel):
    genre: str
    label_ja: str
    # direct_count + 子の合計。サイドバーの親行に出す数字
    unread_count: int
    # そのキーが直接付いている記事数（子ルールがまだ無いタグの記事）
    direct_count: int = 0
    children: list["GenreCountOut"] = []


class GenreRuleOut(BaseModel):
    id: int
    tag: str


class GenreOut(BaseModel):
    id: int
    key: str
    label_ja: str
    priority: int
    # NULL が親ジャンル。値を持つものが子（階層は 2 段固定）
    parent_id: int | None = None
    # 管理 UI がチップの削除に rule id を使うので、タグ名だけでなく id も返す
    rules: list[GenreRuleOut] = []
    generic_rules: list[GenreRuleOut] = []
    # 変更系エンドポイントは全件再分類した件数をここに詰める（作成直後は 0）
    reclassified: int = 0


class GenreCreate(BaseModel):
    key: str
    label_ja: str
    priority: int = 100
    parent_id: int | None = None


class GenreUpdate(BaseModel):
    label_ja: str | None = None
    priority: int | None = None
    # 明示的に None を送ると親を外してトップレベルへ上げる。
    # 「未指定」と区別するため、ルーター側は model_fields_set を見る
    parent_id: int | None = None


class GenreRuleCreate(BaseModel):
    tag: str
    genre_id: int
    is_generic: bool = False


class ReclassifyResult(BaseModel):
    reclassified: int


class SeedSubgenresResult(BaseModel):
    created: int
    moved: int
    reclassified: int


# --- Genre split suggestions ---

class ProposedChildOut(BaseModel):
    key: str
    label_ja: str
    tags: list[str]
    estimated_unread: int


class SplitSuggestionOut(BaseModel):
    id: int
    genre_key: str
    strategy: str
    # 検知時の未読件数（モデルの列名は before_count。SQL 予約語を避けている）
    before: int
    # 影響を受ける（genre_key 自身を含む）バケット群の、適用後の最大件数。
    # genre_key 自身の適用後件数ではない（それは projected_target）
    projected_max: int
    # genre_key 自身の適用後の実測件数。demote_generic では大きく縮む一方、
    # 譲り先の既存ジャンルが projected_max 側で上限をわずかに超えることがある
    projected_target: int
    children: list[ProposedChildOut] = []
    demote_tags: list[str] = []
    created_at: str
    # バックエンドの有効な genre_unread_limit（env で上書きされうる）。
    # フロントエンドがこの値をハードコードしないよう、都度ここで渡す
    limit: int


class ApplySuggestionBody(BaseModel):
    # {child_key: label_ja} の上書き。承認ダイアログで直した名前が入る
    labels: dict[str, str] = {}


class ApplySuggestionResult(BaseModel):
    created: int
    moved: int
    reclassified: int


# --- Pagination ---

class PaginatedArticles(BaseModel):
    items: list[ArticleOut]
    total: int
    offset: int
    limit: int


# --- Headline scan ---

# 見出しスキャン表示 1 行分。本文・概要は持たない（一覧を一括で返すため軽く保つ）
class HeadlineOut(BaseModel):
    id: int
    title: str
    url: str
    feed_title: str | None
    published_at: str | None
    genre: str | None
    is_read: bool
    is_saved: bool
    # 判断用の 1 行（未生成は None）。タップで開く要約全体と、同じ話題の束への所属
    gist: str | None = None
    ai_summary: str | None = None
    story_id: int | None = None
    story_label: str | None = None


class HeadlinesResponse(BaseModel):
    items: list[HeadlineOut]
    # 上限で切り詰めたとき True。UI は「先頭 N 件のみ」と出す
    truncated: bool


class MarkReadRequest(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=2000)
    is_read: bool = True


# --- Chat ---

class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str


class ArticleChatRequest(BaseModel):
    message: str
    history: list[ChatMessage] = []
    # True: 質問の文面にかかわらず必ず Web 検索する。False/省略: 従来のトリガー判定
    force_web_search: bool = False


class ChatSource(BaseModel):
    title: str
    url: str


class ArticleChatResponse(BaseModel):
    message: str
    search_used: bool = False
    sources: list[ChatSource] = []


class ChatSuggestionsResponse(BaseModel):
    questions: list[str] = []
    # この呼び出しで LLM を叩いたか（キャッシュ返却なら False）
    generated: bool = False


class ChatFollowupRequest(BaseModel):
    history: list[ChatMessage] = []


# --- Source coverage ---

class SubscribedHostsOut(BaseModel):
    """引用フィードから除外される「購読済みサイト」の状態（読み取り専用）。"""

    enabled: bool
    hosts: list[str]
