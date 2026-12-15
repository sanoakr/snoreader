"""SQLAlchemy ORM models."""

from datetime import datetime, timezone

from sqlalchemy import Boolean, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


class Base(DeclarativeBase):
    pass


class Feed(Base):
    __tablename__ = "feeds"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    url: Mapped[str] = mapped_column(String, unique=True, nullable=False)
    title: Mapped[str | None] = mapped_column(String)
    site_url: Mapped[str | None] = mapped_column(String)
    description: Mapped[str | None] = mapped_column(Text)
    favicon_url: Mapped[str | None] = mapped_column(String)
    fetch_interval_minutes: Mapped[int] = mapped_column(Integer, default=60)
    # まとめ表示の窓の長さ（時間）。NULL = まとめなし。1 日を割り切れる値のみ（schemas で検証）
    digest_interval_hours: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_fetched_at: Mapped[str | None] = mapped_column(String)
    error_count: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(String, default=_utcnow)
    updated_at: Mapped[str] = mapped_column(String, default=_utcnow, onupdate=_utcnow)

    articles: Mapped[list["Article"]] = relationship(back_populates="feed", cascade="all, delete-orphan")


class DigestItem(Base):
    """まとめ表示フィードの 1 エントリ。articles には入れず、ここに置く。

    主キー (feed_id, guid) は、まとめ済みになったあとも残す。これが「一度まとめた
    ものは二度と出さない」の実体で、毎時の再取得で同じエントリが記事として復活
    しないようにする（取り込み側が (feed_id, guid) の存在で弾く）。
    digest_article_id が NULL = まだどのまとめにも入っていない。
    """

    __tablename__ = "digest_items"

    feed_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("feeds.id", ondelete="CASCADE"), primary_key=True
    )
    guid: Mapped[str] = mapped_column(String, primary_key=True)
    url: Mapped[str] = mapped_column(String, nullable=False)
    title: Mapped[str] = mapped_column(String, nullable=False, default="")
    published_at: Mapped[str | None] = mapped_column(String, nullable=True)
    # 窓の判定に使う（published_at は日付だけのフィードがあり、窓を分けられない）
    fetched_at: Mapped[str] = mapped_column(String, nullable=False)
    digest_article_id: Mapped[int | None] = mapped_column(Integer, nullable=True)


class Article(Base):
    __tablename__ = "articles"
    __table_args__ = (
        UniqueConstraint("feed_id", "guid", name="uq_feed_guid"),
        Index("idx_articles_feed_id", "feed_id"),
        Index("idx_articles_published_at", "published_at"),
        Index("idx_articles_is_read", "is_read"),
        Index("idx_articles_is_saved", "is_saved"),
        Index("idx_articles_normalized_url", "normalized_url"),
        Index("idx_articles_genre", "genre"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    feed_id: Mapped[int] = mapped_column(Integer, ForeignKey("feeds.id", ondelete="CASCADE"), nullable=False)
    guid: Mapped[str] = mapped_column(String, nullable=False)
    url: Mapped[str] = mapped_column(String, nullable=False)
    # フィード横断の重複判定キー（比較専用。utm 等除去済み）。既存 DB では lifespan でバックフィルされる
    normalized_url: Mapped[str | None] = mapped_column(String, nullable=True)
    title: Mapped[str] = mapped_column(String, nullable=False, default="")
    summary: Mapped[str] = mapped_column(Text, default="")
    content: Mapped[str | None] = mapped_column(Text)
    author: Mapped[str | None] = mapped_column(String)
    image_url: Mapped[str | None] = mapped_column(String)
    published_at: Mapped[str | None] = mapped_column(String)
    fetched_at: Mapped[str] = mapped_column(String, default=_utcnow)
    is_read: Mapped[bool] = mapped_column(Boolean, default=False)
    read_at: Mapped[str | None] = mapped_column(String)
    is_saved: Mapped[bool] = mapped_column(Boolean, default=False)
    saved_at: Mapped[str | None] = mapped_column(String)
    ai_summary: Mapped[str | None] = mapped_column(Text)
    ai_score: Mapped[float | None] = mapped_column(Float)
    tag_suggestions: Mapped[str | None] = mapped_column(String, nullable=True)
    # チャットの質問候補（JSON 配列文字列）。null = 未生成、ユーザー操作で初めて作る
    chat_suggestions: Mapped[str | None] = mapped_column(String, nullable=True)
    # null = 未試行 or 成功
    # "not_found" (404) / "forbidden" (403) / "error" (5xx/timeout/net) / "skipped"
    extract_status: Mapped[str | None] = mapped_column(String, nullable=True)
    extract_attempts: Mapped[int] = mapped_column(Integer, default=0)
    # タグ候補から決めたジャンル（genre_classifier）。null = 未分類
    genre: Mapped[str | None] = mapped_column(String, nullable=True)
    # 一覧から外した日時。is_read は変えないので article_cleanup の削除対象にならない
    dismissed_at: Mapped[str | None] = mapped_column(String, nullable=True)
    # kioku が検索で引くための参照用要約（Saved の記事のみ生成）。人が読む ai_summary とは別物。
    # null = 未生成。version は "<model>/ref-v<N>"、basis は "content"（本文から）か "excerpt"（フィード抜粋から）
    reference_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    reference_summary_at: Mapped[str | None] = mapped_column(String, nullable=True)
    reference_summary_version: Mapped[str | None] = mapped_column(String, nullable=True)
    reference_basis: Mapped[str | None] = mapped_column(String, nullable=True)
    # 見出し表示用の判断材料 1 行（gist_writer）と、同じ話題の束（stories）への所属。
    # 一度決めた束は組み替えない（読んでいる最中に並びが変わらないように）。
    # gist_version は書いたプロンプトの版で、これが変わっても作り直さない
    gist: Mapped[str | None] = mapped_column(Text, nullable=True)
    story_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("stories.id", ondelete="SET NULL"), nullable=True
    )
    gist_version: Mapped[str | None] = mapped_column(String, nullable=True)

    feed: Mapped["Feed"] = relationship(back_populates="articles")
    tags: Mapped[list["Tag"]] = relationship(secondary="article_tags", back_populates="articles")


class Genre(Base):
    """記事のジャンル定義。粒度は運用しながら変えるため DB に持つ。"""

    __tablename__ = "genres"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    key: Mapped[str] = mapped_column(String, unique=True, nullable=False)
    label_ja: Mapped[str] = mapped_column(String, nullable=False)
    # 小さいほど優先。タグが複数ジャンルにヒットしたときの解決順
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    # NULL が親ジャンル。値を持つものが子。階層は 2 段固定（API 側で検証する）
    parent_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("genres.id", ondelete="CASCADE"), nullable=True
    )
    created_at: Mapped[str] = mapped_column(String, default=_utcnow)

    rules: Mapped[list["GenreRule"]] = relationship(
        back_populates="genre", cascade="all, delete-orphan"
    )
    # 親を消したら子も消える。SQLite の外部キー制約だけに頼らず ORM 側でも伝播させる
    children: Mapped[list["Genre"]] = relationship(
        back_populates="parent", cascade="all, delete-orphan"
    )
    parent: Mapped["Genre | None"] = relationship(
        back_populates="children", remote_side="Genre.id"
    )


class GenreRule(Base):
    """タグ候補 1 語 → ジャンルの割り当て。"""

    __tablename__ = "genre_rules"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tag: Mapped[str] = mapped_column(String, unique=True, nullable=False)
    genre_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("genres.id", ondelete="CASCADE"), nullable=False
    )
    # True のルールは、通常ルールが 1 つも当たらなかったときだけ使う
    is_generic: Mapped[bool] = mapped_column(Boolean, default=False)

    genre: Mapped["Genre"] = relationship(back_populates="rules")


class GenreSplitSuggestion(Base):
    """未読が上限を超えた葉ジャンルの分割案。

    検知はフィード取得サイクル（1 時間ごと）、閲覧は後から。LaunchAgent は
    make deploy で頻繁に再起動するのでメモリ保持では LLM 命名をやり直すことになる。
    「無視」も永続が必要で、dismissed_at_count より未読が増えたときだけ再提案する。
    """

    __tablename__ = "genre_split_suggestions"
    __table_args__ = (Index("idx_split_suggestions_genre_key", "genre_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # 超過していた葉ジャンルのキー。other は genres に行を持たないので FK にはしない
    genre_key: Mapped[str] = mapped_column(String, nullable=False)
    strategy: Mapped[str] = mapped_column(String, nullable=False)
    # SplitProposal の JSON シリアライズ
    payload: Mapped[str] = mapped_column(Text, nullable=False)
    # before は SQL 予約語なので列名を変える（API では before で出す）
    before_count: Mapped[int] = mapped_column(Integer, nullable=False)
    projected_max: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[str] = mapped_column(String, default=_utcnow)
    dismissed_at: Mapped[str | None] = mapped_column(String, nullable=True)
    # 無視した時点の未読件数。これより増えるまで再提案しない
    dismissed_at_count: Mapped[int | None] = mapped_column(Integer, nullable=True)


class Tag(Base):
    __tablename__ = "tags"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String, unique=True, nullable=False)
    name_ja: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[str] = mapped_column(String, default=_utcnow)

    articles: Mapped[list["Article"]] = relationship(secondary="article_tags", back_populates="tags")


class ExcludePattern(Base):
    """フェッチ時に URL がマッチしたら記事を保存せずスキップするパターン。"""

    __tablename__ = "exclude_patterns"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    pattern: Mapped[str] = mapped_column(String, unique=True, nullable=False)
    created_at: Mapped[str] = mapped_column(String, default=_utcnow)


class ArticleTag(Base):
    __tablename__ = "article_tags"

    article_id: Mapped[int] = mapped_column(Integer, ForeignKey("articles.id", ondelete="CASCADE"), primary_key=True)
    tag_id: Mapped[int] = mapped_column(Integer, ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True)
    is_auto: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[str] = mapped_column(String, default=_utcnow)


class Story(Base):
    """同じ出来事・案件についての記事の束。続報や別媒体の報道も同じ束に入る。

    候補探しは所属記事の現在のジャンルから引くので、genre は参考値（作成時のもの）で更新しない。
    """

    __tablename__ = "stories"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    genre: Mapped[str | None] = mapped_column(String, nullable=True)
    label: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[str] = mapped_column(String, default=_utcnow)
    # 所属記事のうち一番新しいものの時刻
    last_article_at: Mapped[str | None] = mapped_column(String, nullable=True)
