"""別の商品の動画を「関連動画」に出さないための除外表 (navi-brain#309)。

data/video_rejects.json の ASIN x 動画 ID を読む。題名を読んで確かめた物だけを載せる。
同じシリーズの別の型は「関連動画」として間違いではないので載せない。
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

REJECTS_PATH = Path(__file__).resolve().parent.parent / "data" / "video_rejects.json"

_VIDEO_ID_RE = re.compile(r"(?:[?&]v=|youtu\.be/|/embed/|/shorts/|/vi/)([\w-]{11})(?![\w-])")


def video_id(item: Any) -> str:
    """動画の要素 (url / link / embed_html) から YouTube の動画 ID を読む。無ければ空。"""
    if not isinstance(item, dict):
        return ""
    for key in ("url", "link", "embed_html"):
        m = _VIDEO_ID_RE.search(str(item.get(key) or ""))
        if m:
            return m.group(1)
    return ""


@lru_cache(maxsize=4)
def _load(path: str) -> dict[str, frozenset[str]]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out: dict[str, set[str]] = {}
    for row in data.get("rejected") or []:
        out.setdefault(str(row["asin"]).upper(), set()).add(str(row["id"]))
    return {asin: frozenset(ids) for asin, ids in out.items()}


def drop_rejected(asin: Any, items: Any, path: Path | None = None) -> list[Any]:
    """除外表にある動画を外した一覧を返す。元の一覧は変えない。"""
    rejected = _load(str(path or REJECTS_PATH)).get(str(asin or "").upper(), frozenset())
    return [it for it in items or [] if not (rejected and video_id(it) in rejected)]
