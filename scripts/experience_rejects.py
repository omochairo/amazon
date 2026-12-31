"""別の商品の口コミと確かめた体験談素材を、記事の書き手に渡さない (navi-brain#308)。

`data/raw/per_asin/<ASIN>/experience.json` の snippets には、同じメーカーの別の型や
名前の似た別の商品の感想が混ざることがある。元のファイルは掘り直しで作り直されるので、
そこに印を付けても消える。確かめた文は `data/experience_rejects.json` に文のハッシュで残し、
読む側で外す。掘り直して同じ文がまた取れても外れる。

判断できない物は台帳に載せない (外すと正しい素材まで減る)。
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


def drop_rejected(asin: str, data: Any, path: str | Path | None = None) -> Any:
    """experience.json の中身から、台帳にある文を除いた写しを返す (元の dict は変えない)。"""
    keys = load(path).get(asin)
    snippets = data.get("snippets") if isinstance(data, dict) else None
    if not keys or not isinstance(snippets, list):
        return data
    return {**data, "snippets": [
        s for s in snippets if not (isinstance(s, dict) and text_key(s.get("text")) in keys)]}


def rejected_positions(asin: str, data: Any, path: str | Path | None = None) -> list[int]:
    """台帳にある文が snippets の何番目か (0 から)。ファイルを直接読む書き手に伝えるため。"""
    keys = load(path).get(asin)
    snippets = data.get("snippets") if isinstance(data, dict) else None
    if not keys or not isinstance(snippets, list):
        return []
    return [i for i, s in enumerate(snippets) if isinstance(s, dict) and text_key(s.get("text")) in keys]
