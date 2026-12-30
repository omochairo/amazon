"""検索のデータから、先に確かめる商品ページを選ぶ (navi-brain#301)。

  store_search_pages   「どこで売ってる」「トイザらス」など、買う店を探す検索で表示された商品ページ
  growing_pages        この 4 週に検索からよく読まれた商品ページ (次の週も読まれる見込みが高い)

元のデータ (data/analytics/gsc_history/) は private の置き場から取る (scripts/private_analytics.py)。
手元に無い・古い・壊れているときは空を返し、呼ぶ側は今までどおりの順番で動く。
検索語と数値は公開の記録・ログに出さない。返すのは ASIN だけ。
"""
from __future__ import annotations

import json
import pathlib
import re
import unicodedata
from collections import Counter
from datetime import date
from typing import Any, Iterator

import store_list

GSC_DIR = pathlib.Path("data/analytics/gsc_history")
MAX_STALE_DAYS = 28         # 最新の週がこれより古ければ使わない (取り込みが止まっている)

STORE_WEEKS = 8
# 週の記録 1 つにつき 7 日分。GROWING_CLICKS は 4 週の合計
GROWING_WEEKS = 4
GROWING_CLICKS = 3
# 店の名前は data/stores.yaml の words。ここは店の名前の無い聞き方
_STORE_WORDS = ("どこ", "売って", "売ってる", "販売店", "取扱店", "取り扱い店", "店頭", "店舗", "在庫", "再販", "再入荷", "予約",
                "定価", "ヨドバシ")

_PAGE_RE = re.compile(r"/products/([0-9a-z]{10})(?:[/?#]|$)", re.IGNORECASE)


def _norm(text: Any) -> str:
    return unicodedata.normalize("NFKC", str(text or "")).lower()


def _weeks(root: pathlib.Path, n: int, today: date) -> list[dict[str, Any]]:
    """新しい順に n 週。最新の週が古いときは空。"""
    out = []
    for p in sorted(pathlib.Path(root).glob("20??-W??.json"), reverse=True)[:n]:
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(d, dict):
            out.append(d)
    if not out:
        return []
    try:
        end = date.fromisoformat(str((out[0].get("range") or {}).get("end"))[:10])
    except (ValueError, AttributeError):
        return []
    return out if (today - end).days <= MAX_STALE_DAYS else []


def _rows(weeks: list[dict[str, Any]], kind: str) -> Iterator[tuple[str, dict[str, Any]]]:
    for w in weeks:
        for r in w.get(kind) or []:
            m = _PAGE_RE.search(str(r.get("page") or "")) if isinstance(r, dict) else None
            if m:
                yield m.group(1).upper(), r


def _top(score: Counter, limit: int) -> list[str]:
    return [a for a, n in sorted(score.items(), key=lambda t: (-t[1], t[0])) if n > 0][:limit]


def store_search_pages(limit: int, today: date, root: pathlib.Path = GSC_DIR) -> list[str]:
    """買う店を探す検索で表示された商品ページ。表示の多い順。"""
    words = [_norm(w) for w in (*_STORE_WORDS, *(w for s in store_list.load() for w in s.words))]
    shown: Counter = Counter()
    for asin, r in _rows(_weeks(root, STORE_WEEKS, today), "by_combo"):
        q = _norm(r.get("query"))
        if any(w in q for w in words):
            shown[asin] += int(r.get("impressions") or 0)
    return _top(shown, limit)


def growing_pages(limit: int, today: date, root: pathlib.Path = GSC_DIR) -> list[str]:
    """この 4 週に検索から GROWING_CLICKS 回以上読まれた商品ページ。多い順。

    一覧は持たない。元の記録が毎週増えるので、呼ぶたびに新しい週で選び直される。
    """
    clicks: Counter = Counter()
    for asin, r in _rows(_weeks(root, GROWING_WEEKS, today), "by_page"):
        clicks[asin] += int(r.get("clicks") or 0)
    return _top(Counter({a: n for a, n in clicks.items() if n >= GROWING_CLICKS}), limit)


def merged(*lists: list[str]) -> list[str]:
    """順番の一覧を、先頭から交互に 1 本にする (どちらの上位も先に来る)。"""
    out: dict[str, None] = {}
    for i in range(max(map(len, lists), default=0)):
        for lst in lists:
            if i < len(lst):
                out[lst[i]] = None
    return list(out)
