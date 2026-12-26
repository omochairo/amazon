"""安全性を点数でなく言葉で出す (navi-brain#291・K の決定 2026-12-26)。

以前の「安全性 x.x / 5」は、ほとんどメーカーの格付けだけで決まっていた。ここでは
「どの認証を、どの出典で確かめたか」だけを言葉にする。メーカーの大小では文を変えない。

認証として出すのは、記事の ``product.certifications`` にあり、かつ ``claims`` に同じ認証の
記述があって出典 (``supporting_source_ids``) までたどれるものだけ。「ST マーク基準相当」の
ような書き方は認証の取得ではないので数えない。
"""
from __future__ import annotations

import re
import urllib.parse
from typing import Any

# (certifications の値, 表示名, 記述の中での書き方)。並びは表示の順。
# FSC は木材の産地の認証で、安全の認証ではないので入れない。
_MARKS: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    ("ST", "STマーク", re.compile(r"(?<![A-Za-z])ST(?![A-Za-z])")),
    ("PSC", "PSCマーク", re.compile(r"(?<![A-Za-z])PSC(?![A-Za-z])")),
    ("CE", "CEマーク", re.compile(r"(?<![A-Za-z])CE(?![A-Za-z])")),
    ("EN71", "EN71（欧州のおもちゃの安全規格）", re.compile(r"EN\s?-?71")),
    ("ASTM", "ASTM規格（米国の安全規格）", re.compile(r"ASTM")),
    ("AP", "APマーク（画材の安全の認証）", re.compile(r"(?<![A-Za-z])AP(?![A-Za-z])")),
)
# 素材の検査で、おもちゃの認証の代わりにはならない (#11926 項目2)。別の文で出す。
_FOOD = ("食品衛生法", "食品衛生法", re.compile(r"食品衛生"))

_NOT_ACQUIRED = re.compile(r"相当|同等|準じ|類似|取得していない|取得はない|見当たら|確認でき(?:ない|ません|ず)|確認されてい(?:ない|ません)"
                           r"|取得してい(?:ません|ず)|付いてい(?:ない|ません)|記載(?:は|が)?(?:な[いし]|ありません)|不明|未取得|未確認|対象外")

NONE_TEXT = "認証は確認していません。パッケージの ST マーク・子供 PSC マークを見てください。"


def _evidence(article: dict[str, Any], rx: re.Pattern[str]) -> dict[str, str] | None:
    """その認証を書いた記述の出典を 1 つ返す。通販のページより、それ以外を先に選ぶ。"""
    sources = {s.get("id"): s.get("url") for s in article.get("sources") or []
               if isinstance(s, dict) and isinstance(s.get("url"), str)}
    urls: list[str] = []
    for c in article.get("claims") or []:
        text = c.get("claim") if isinstance(c, dict) else None
        if not isinstance(text, str) or not rx.search(text) or _NOT_ACQUIRED.search(text):
            continue
        urls += [sources[i] for i in c.get("supporting_source_ids") or [] if sources.get(i)]
    hosted = [(u, (urllib.parse.urlsplit(u).hostname or "").removeprefix("www.")) for u in urls]
    hosted = [(u, h) for u, h in hosted if h]
    if not hosted:
        return None
    shops = (".amazon.co.jp", ".rakuten.co.jp", ".yahoo.co.jp")
    url, host = min(hosted, key=lambda x: ("." + x[1]).endswith(shops))  # 同じなら先に書かれた方
    return {"url": url, "host": host}


def view(article: dict[str, Any]) -> dict[str, Any]:
    """``{"marks": [{label, url, host}], "food": {...} | None, "none_text": str | None}``。"""
    product = article.get("product") if isinstance(article.get("product"), dict) else {}
    certs = {str(c).strip().upper() for c in product.get("certifications") or [] if c}
    marks = []
    for key, label, rx in _MARKS:
        found = _evidence(article, rx) if key in certs else None
        if found:
            marks.append({"label": label, **found})
    food = _evidence(article, _FOOD[2]) if _FOOD[0] in certs else None
    return {"marks": marks, "food": {"label": _FOOD[1], **food} if food else None,
            "none_text": None if marks else NONE_TEXT}


def mark_names(article: dict[str, Any]) -> list[str]:
    """確かめた認証の短い名前 (診断が「安全・安心」で優先するのに使う)。"""
    return [re.sub(r"（.*", "", m["label"]) for m in view(article)["marks"]]
