"""知育スコアを付けない品か (navi-brain#291)。

紙の絵本 (picture_book_trial) と、data/no_score_items.yaml に書いたおもちゃではない品
(収納・家具・文房具など)。点を計算する所はここだけを見る。
一覧が読めないときは空にする (= 今までどおり点が付く。ビルドは止めない)。
"""
from __future__ import annotations

import functools
import pathlib
import sys

import yaml

import picture_book_trial

PATH = pathlib.Path(__file__).resolve().parent.parent / "data" / "no_score_items.yaml"


@functools.lru_cache(maxsize=None)
def _load(path: str) -> dict[str, dict]:
    try:
        rows = (yaml.safe_load(pathlib.Path(path).read_text(encoding="utf-8")) or {}).get("items") or []
        return {r["asin"]: r for r in rows if isinstance(r, dict) and isinstance(r.get("asin"), str)}
    except Exception as e:  # noqa: BLE001 — 一覧が壊れても本流は止めない
        print(f"warning: no-score item list unreadable: {e}", file=sys.stderr)
        return {}


def is_non_toy(asin) -> bool:
    """おもちゃではない品 (紙の絵本は含まない)。"""
    return isinstance(asin, str) and asin in _load(str(PATH))


def is_no_score(asin) -> bool:
    """点を付けない品 (紙の絵本を含む)。"""
    return is_non_toy(asin) or picture_book_trial.is_trial(asin)
