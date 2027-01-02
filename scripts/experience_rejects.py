"""別の商品の口コミと確かめた体験談素材を、記事の書き手に渡さない (navi-brain#308)。

`data/raw/per_asin/<ASIN>/experience.json` の snippets には、同じメーカーの別の型や
名前の似た別の商品の感想が混ざることがある。元のファイルは掘り直しで作り直されるので、
そこに印を付けても消える。確かめた文は `data/experience_rejects.json` に文のハッシュで残し、
読む側で外す。掘り直して同じ文がまた取れても外れる。

判断できない物は台帳に載せない (外すと正しい素材まで減る)。

新しく掘った文は、`scripts/mine_experience.py` が書く前に見直し、別の商品の話だけをした文に
`about_other` (その商品の名前) を付ける。文は消さず、台帳と同じくここで外す。
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Any

REJECTS_PATH = Path(__file__).resolve().parent.parent / "data" / "experience_rejects.json"


def text_key(text: Any) -> str:
    """文の照合に使う鍵。空白と全角・半角の違いは無視する。"""
    norm = re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(text or "")))
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]


@lru_cache(maxsize=8)
def load(path: str | Path | None = None) -> dict[str, frozenset[str]]:
    """ASIN → 外す文の鍵。台帳が無い・読めないときは空 (何も外さない)。"""
    try:
        data = json.loads(Path(path or REJECTS_PATH).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        print(f"warning: experience_rejects を読めないので何も外さない: {e}", file=sys.stderr)
        return {}
    rejected = data.get("rejected") if isinstance(data, dict) else None
    if not isinstance(rejected, dict):
        return {}
    return {
        asin: frozenset(str(r["key"]) for r in rows if isinstance(r, dict) and r.get("key"))
        for asin, rows in rejected.items() if isinstance(rows, list)
    }


def _is_rejected(snippet: Any, keys: frozenset[str]) -> bool:
    return isinstance(snippet, dict) and (
        bool(snippet.get("about_other")) or text_key(snippet.get("text")) in keys)


def drop_rejected(asin: str, data: Any, path: str | Path | None = None) -> Any:
    """experience.json の中身から、台帳にある文と別の商品の印が付いた文を除いた写しを返す
    (元の dict は変えない)。"""
    bad = set(rejected_positions(asin, data, path))
    if not bad:
        return data
    return {**data, "snippets": [s for i, s in enumerate(data["snippets"]) if i not in bad]}


def rejected_positions(asin: str, data: Any, path: str | Path | None = None) -> list[int]:
    """書き手に渡さない文が snippets の何番目か (0 から)。ファイルを直接読む書き手に伝えるため。"""
    snippets = data.get("snippets") if isinstance(data, dict) else None
    if not isinstance(snippets, list):
        return []
    keys = load(path).get(asin) or frozenset()
    return [i for i, s in enumerate(snippets) if _is_rejected(s, keys)]
