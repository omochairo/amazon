"""公開中の記事から、どのおもちゃにも当てはまる説明書型の注意だけを外す (navi-brain#287 D)。

語で一律に消すと「引っ張る力が強いと倒れる」のような選ぶ役に立つ文まで消えるので、1 文ずつ読んで
決めた一覧 (``data/hidden_sentences.json`` の ``{ASIN: {元の文: 差し替え}}``) にある文だけを扱う。
差し替えが空ならその文を出さず、事実と注意が混ざる文は事実だけの文に差し替える。記事 JSON は変えないので、一覧から消せば元に戻る。記事が書き直されて文が無くなった行は、何もせず読み飛ばす。

対象は 安全性の節・FAQ の答え・向かない人・気になるところ の 4 つ。FAQ の答えと「気になるところ」は、
外すと空になるなら残す (質問だけ・見出しだけの欄を作らない)。
"""
from __future__ import annotations

import json
import pathlib
import re
from typing import Any

DEFAULT_PATH = "data/hidden_sentences.json"


def load(path: str | pathlib.Path = DEFAULT_PATH) -> dict[str, dict[str, str]]:
    p = pathlib.Path(path)
    if not p.exists():
        return {}
    return json.loads(p.read_text(encoding="utf-8"))["items"]


# 前の文を外して節の先頭に来た文の、受ける相手の無くなったつなぎの語
_LEAD_IN = re.compile(r"^(?:一方で|ただし|また|しかし|なお|さらに|そのため)、")


def _rewrite(text: str, sentences: dict[str, str]) -> str:
    """1 文まるごとの一致だけを差し替える (頭は先頭・句点・改行の直後、終わりは句点か改行か末尾)。"""
    for s, new in sentences.items():
        text = re.sub(r"(^|(?<=[。\n]))[ 　]*" + re.escape(s) + r"((?<=。)|(?=\n|$))", lambda m, new=new: new, text)
    return text.strip()


def apply(data: dict[str, Any], sentences: dict[str, str] | None) -> int:
    """``data`` をその場で書き換え、変えた要素の数を返す。"""
    if not sentences:
        return 0
    n = 0
    nar = data.get("narrative")
    note = nar.get("safety_note") if isinstance(nar, dict) else None
    if isinstance(note, str):
        new = _rewrite(note, sentences)
        if new != note.strip():
            n += 1
            new = new if note.strip().startswith(new[:8]) else _LEAD_IN.sub("", new)
        nar["safety_note"] = new
    elif isinstance(note, list):
        kept = []
        for p in note:
            new = _rewrite(p, sentences) if isinstance(p, str) else p
            n += isinstance(p, str) and new != p.strip()
            if new:
                kept.append(new)
        first = next((p.strip() for p in note if isinstance(p, str) and p.strip()), "")
        if kept and isinstance(kept[0], str) and not first.startswith(kept[0][:8]):
            kept[0] = _LEAD_IN.sub("", kept[0])
        nar["safety_note"] = kept

    for key in ("faq", "faq_extended", "faq_merged"):
        for q in data.get(key) or []:
            answer = q.get("answer") if isinstance(q, dict) else None
            if isinstance(answer, str):
                new = _rewrite(answer, sentences)
                if new and new != answer.strip():
                    q["answer"] = new
                    n += 1

    for parent, key, may_be_empty in (("persona_fit", "not_recommended_for", True), ("product", "cons", False)):
        box = data.get(parent)
        items = box.get(key) if isinstance(box, dict) else None
        if isinstance(items, list):
            left = [y for x in items if (y := sentences.get(x, x) if isinstance(x, str) else x)]
            if left or may_be_empty:
                n += sum(isinstance(x, str) and x in sentences for x in items)
                box[key] = left
    return n
