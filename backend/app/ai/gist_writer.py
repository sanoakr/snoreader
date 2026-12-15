"""見出し表示用の「判断用 1 行」と、同じ話題の束への所属を決める LLM 呼び出し。

タイトルだけでは開くか決められない、という不足を補う 1 行（gist）を書かせ、同じ呼び出しで
「直近の話題のどれの続きか／新しい話題か」も返させる。結果は記事に保存し、束は後から組み替えない
（読んでいる最中に並びが変わらないように）。
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass

from app.ai.llm_client import chat_completion

logger = logging.getLogger(__name__)

# gist を書いたプロンプトの版。記録のためだけで、これが変わっても作り直さない（束が組み替わるため）
GIST_PROMPT_VERSION = "gist-v1"
# プロンプトで指示する約 40 字よりかなり緩い安全網。説明文を垂れ流したときだけ落とす
MAX_GIST_LENGTH = 60
# 返答の上限トークン。Ollama(reasoning_effort=none) は思考本文と </think> を content に落とすことがあり
# （qwen3.8 で 24 回中 11 回）、予算が小さいと </think> に届く前に切れて、その回は丸ごと失敗する。
# 思考 + JSON が収まる余裕を取る（llm_client が </think> で分割して回答だけを返す）
GIST_MAX_TOKENS = 1024
# 話題名は束の見出しに 1 行で出す。長い説明を垂れ流したときだけ切る
MAX_LABEL_LENGTH = 40

_NEW = "new"
_THINK_BLOCK = re.compile(r"<think>.*?</think>", re.DOTALL)

_SYSTEM_PROMPT = (
    "You help a reader decide whether to open a news article, and group articles about the same story.\n"
    "Return ONLY one JSON object, no other text:\n"
    '{"gist": "<Japanese, about 40 characters>", "story": <candidate id or "new">, '
    '"label": "<short Japanese story name, only when story is \\"new\\">"}\n\n'
    "Rules for gist:\n"
    "- Always Japanese, about 40 characters, one line\n"
    "- Say what the title does NOT say: what is new, or who it concerns. Never restate the title\n\n"
    "Rules for story:\n"
    "- Choose a candidate id only when the article is about the SAME concrete event or matter "
    "(a follow-up, another outlet's report, or a new angle on that event all count)\n"
    "- A merely similar topic is NOT the same story: two different companies' data leaks are two stories\n"
    '- If no candidate fits, use "new" and give a short label for the story'
)


@dataclass(frozen=True)
class StoryCandidate:
    """束の候補。titles は所属記事のタイトル（数件）。"""

    id: int
    label: str
    titles: list[str]


@dataclass(frozen=True)
class GistResult:
    """gist と所属。story_id と new_label は高々どちらか一方だけが入り、
    話題の判定が使えなかったときは両方 None（gist だけ保存する）。"""

    gist: str
    story_id: int | None
    new_label: str | None


def _extract_json_object(raw: str) -> dict | None:
    text = _THINK_BLOCK.sub("", raw)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _as_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def parse_gist_output(raw: str, title: str, candidate_ids: set[int]) -> GistResult | None:
    """LLM の出力を検証して GistResult にする。gist が使えなければ None。

    話題の部分だけが壊れているときは gist だけ残す（束なしの普通の行として出せる）。
    候補にない id は「新しい話題」として扱う。
    """
    data = _extract_json_object(raw)
    if data is None:
        return None

    gist = data.get("gist")
    if not isinstance(gist, str):
        return None
    gist = gist.strip()
    if not gist or len(gist) > MAX_GIST_LENGTH or gist == title.strip():
        return None

    story = data.get("story")
    if story == _NEW or (isinstance(story, str) and story.strip().lower() == _NEW):
        label = data.get("label")
        label = label.strip() if isinstance(label, str) else ""
        return GistResult(gist, None, (label or title)[:MAX_LABEL_LENGTH])

    story_id = _as_int(story)
    if story_id is None:
        return GistResult(gist, None, None)
    if story_id in candidate_ids:
        return GistResult(gist, story_id, None)
    # 候補にない id は新しい話題として扱う
    return GistResult(gist, None, title[:MAX_LABEL_LENGTH])


def _format_candidates(candidates: list[StoryCandidate]) -> str:
    if not candidates:
        return "(none)"
    blocks = []
    for c in candidates:
        titles = "\n".join(f"    - {t}" for t in c.titles)
        blocks.append(f"[{c.id}] {c.label}\n{titles}")
    return "\n".join(blocks)


async def write_gist(
    title: str,
    summary: str,
    candidates: list[StoryCandidate],
    *,
    priority: int,
    lane: str,
) -> GistResult | None:
    """記事 1 件の gist と所属を LLM に決めさせる。LLM が使えない・出力が検証に通らないときは None。"""
    user = (
        f"Article title: {title}\n"
        f"Article summary:\n{summary}\n\n"
        f"Candidate stories (recent, same genre):\n{_format_candidates(candidates)}"
    )
    raw = await chat_completion(
        [{"role": "system", "content": _SYSTEM_PROMPT}, {"role": "user", "content": user}],
        max_tokens=GIST_MAX_TOKENS,
        temperature=0.2,
        priority=priority,
        lane=lane,
    )
    if not raw:
        return None
    result = parse_gist_output(raw, title, {c.id for c in candidates})
    if result is None:
        logger.warning("gist output rejected: %r", raw[:120])
    return result
