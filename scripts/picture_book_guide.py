"""紙の絵本のページに、知育スコアの代わりに出す「この絵本の選びどころ」(navi-brain#291)。

おもちゃの知育スコアは認証マーク・メーカーの格付け・価格で決まり、絵本では安全性が一律 2.0 になる。
絵本には点を付けず、data/picture_book_guide.yaml に書いた 5 項目を出す。対象の本は
picture_book_trial.yaml にある本だけ。まだ 5 項目を書いていない本は、分かる「合う年齢」だけを出す
(点数に戻さない)。
"""
from __future__ import annotations

import functools
import pathlib
import sys
from typing import Any

import yaml

import picture_book_trial

PATH = pathlib.Path(__file__).resolve().parent.parent / "data" / "picture_book_guide.yaml"
# (yaml のキー, 見出し, アイコン)。出す順
ROWS = (
    ("play", "楽しみ方", "🎈"),
    ("age", "合う年齢", "👶"),
    ("length", "1 回の長さ", "⏱️"),
    ("make", "つくりと扱い方", "📘"),
    ("loved", "読み継がれ方", "🏅"),
)


@functools.lru_cache(maxsize=None)
def _load(path: str) -> dict[str, Any]:
    try:
        data = yaml.safe_load(pathlib.Path(path).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception as e:  # noqa: BLE001 — 一覧が壊れてもビルドは止めない (年齢だけ出る)
        print(f"warning: picture book guide unreadable: {e}", file=sys.stderr)
        return {}


def view(asin: Any, target_age: Any = "") -> dict[str, Any] | None:
    """ページとカードに出す中身。絵本 (試しの本) でなければ None。

    fun  … [{key, label, icon}]
    rows … [{key, label, icon, text}] 書いてある項目だけ
    """
    if not picture_book_trial.is_trial(asin):
        return None
    data = _load(str(PATH))
    book = (data.get("books") or {}).get(asin) or {}
    types = data.get("fun_types") or {}
    texts = {**book, "age": book.get("age") or target_age}
    return {
        "fun": [{"key": k, **types[k]} for k in book.get("fun") or [] if k in types],
        "rows": [{"key": k, "label": label, "icon": icon, "text": str(texts[k]).strip()}
                 for k, label, icon in ROWS if str(texts.get(k) or "").strip()],
        "has_make": bool(book.get("make")),
    }
