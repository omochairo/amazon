"""発売日を過ぎた「発売予定」「発売される」をビルド時に過去の言い方へ直す。

記事は発売前に書かれることがあり、本文の「2026年11月21日（土）に発売予定の」が
発売日を過ぎても残る (navi-brain#239)。書き手の JSON は直さず、ビルドのたびに
その日 (JST) と比べて、日付がすぐ前に書かれている言い回しだけを直す。

- 日付が無い「発売予定」は直さない (いつの話か決められない)
- 年月だけの「2026年11月発売予定」は、その月が終わってから直す
- 発売日当日は発売済みとして扱う
"""
from __future__ import annotations

import datetime as _dt
import re
from typing import Any

# 日付 + 曜日 (任意) + 「に」(任意) + 動詞。長い動詞から先に試す。
_PHRASE = re.compile(
    r"(?P<date>(?P<y>\d{4})年(?P<m>\d{1,2})月(?:(?P<d>\d{1,2})日)?)"
    r"(?P<wd>[（(][月火水木金土日](?:・祝|祝)?[）)])?"
    r"(?P<ni>に)?"
    r"(?P<verb>発売予定です|発売されます|発売される|発売予定)"
    r"(?P<no>の)?"
)

# URL や識別子と、外部の記事・動画・本の題名・出典の抜き書き・店の商品名 (引用なので書き換えない) は触らない
_SKIP_KEYS = frozenset({
    "url", "link", "source_url", "asin", "image", "thumbnail", "href",
    "news", "youtube_embeds", "books", "omcha_related", "source_highlights", "prices",
})


def _is_past(m: re.Match, today: _dt.date) -> bool:
    try:
        y, mo = int(m["y"]), int(m["m"])
        if m["d"]:
            return _dt.date(y, mo, int(m["d"])) <= today
        return (y, mo) < (today.year, today.month)
    except ValueError:
        return False


def _replace(m: re.Match) -> str:
    head = m["date"] + (m["wd"] or "") + (m["ni"] or "")
    verb, no = m["verb"], m["no"] or ""
    if verb == "発売予定です":
        return head + "発売されました" + no
    if verb == "発売されます":
        return head + "発売されました" + no
    if verb == "発売される":
        return head + "発売された" + no
    # 発売予定
    if m["ni"] and no:
        return head + "発売された"  # 「〜日に発売予定の新作」→「〜日に発売された新作」
    return head + "発売" + no


def fix_text(text: str, today: _dt.date) -> str:
    if "発売" not in text:
        return text
    return _PHRASE.sub(lambda m: _replace(m) if _is_past(m, today) else m[0], text)


def apply(obj: Any, today: _dt.date) -> tuple[Any, int]:
    """dict / list / str を再帰でたどり、直した結果と直した箇所の数を返す。"""
    if isinstance(obj, str):
        new = fix_text(obj, today)
        if new == obj:
            return obj, 0
        return new, sum(1 for m in _PHRASE.finditer(obj) if _is_past(m, today))
    if isinstance(obj, list):
        total = 0
        for i, v in enumerate(obj):
            obj[i], n = apply(v, today)
            total += n
        return obj, total
    if isinstance(obj, dict):
        total = 0
        for k, v in obj.items():
            if k in _SKIP_KEYS:
                continue
            obj[k], n = apply(v, today)
            total += n
        return obj, total
    return obj, 0
