"""安全性を点数でなく言葉で出す (navi-brain#291・K の決定 2026-12-26)。

以前の「安全性 x.x / 5」は、ほとんどメーカーの格付けだけで決まっていた。ここでは
「どの認証を、どの出典で確かめたか」だけを言葉にする。メーカーの大小では文を変えない。

認証として出すのは、記事の ``product.certifications`` にあり、かつ ``claims`` に同じ認証の
記述があって出典 (``supporting_source_ids``) までたどれるものだけ。「ST マーク基準相当」の
ような書き方は認証の取得ではないので数えない。

それが無い品でも、出典の控え (``claims`` と ``sources[].notes``) に規格の名前が出てくるときは、
その一言を「どこの説明か」を添えて出す (``said``。K の決定 2026-12-27。例: 「安全基準 EN71 に
適合する水性塗料を使用（eurobus.jp の説明）」)。当サイトが認証を確かめたとは言わない。
どちらも無い品では欄ごと出さない (「確認していません」とは書かない。ページの末尾に
「安全性とリコールの確認」がある)。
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

_NOT_ACQUIRED = re.compile(r"相当|同等|準じ|類似|取得していない|取得はない|見当たら|確認でき(?:ない|ません|ず|てい(?:ない|ません)|なかっ)"
                           r"|確認され(?:ず|なかっ|てい(?:ない|ません))|確認中|わけでは|非取得|未公表|表示(?:は|が)?な[いし]"
                           r"|取得してい(?:ません|ず)|付いてい(?:ない|ません)|記載(?:は|が)?(?:な[いし]|ありません)|不明|未取得|未確認|対象外")

# 規格の話でも、この商品のことではない書き方 (メーカー全体・一般論・感想)
_GENERAL = re.compile(r"一般|可能性|重要|言及|扱って|ものづくり|最低限|すべて|全て|シリーズ|製品は|製品の安全|付与|との声|評価|など安全基準|受けていない|基づい|基づき"
                      r"|超える|存在|ソース|技術的|製品安全協会|別商品|他商品|他社|同社|競合|前作|旧モデル|別モデル|[上下]位モデル"
                      r"|欧米|海外では|広く|求められ|義務")
# 「〜との記載あり」「〜を確認」など、控えを書いた人の言葉。引くときは落とす
_TAIL = re.compile(r"(?:である)?(?:こと|旨)?(?:と|の|との|を|が|も)?"
                   r"(?:記載|表記|明記|明示|説明|紹介|仕様|確認|記述|公式説明).*$")
_CLEAN = ((re.compile(r"^(?:また|特徴として)"), ""), (re.compile(r"(?:および|や)対象年齢.*$"), ""),
          (re.compile(r"(?:である)?(?:こと|旨)?$"), ""), (re.compile(r"(?<=て)おり$"), "いる"))
_GENERAL_HOSTS = ("toys.or.jp", "wikipedia.org", "youtube.com", "youtu.be")
_SAID_MAX = 40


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


def _said(article: dict[str, Any]) -> dict[str, str] | None:
    """出典の控えにある、規格の名前が入った短い一言 ``{text, url, host}``。"""
    asin = str((article.get("product") or {}).get("asin") or "")
    sources = [s for s in article.get("sources") or [] if isinstance(s, dict) and isinstance(s.get("url"), str)]
    by_id = {s.get("id"): s["url"] for s in sources}
    texts = [(c["claim"], by_id[i]) for c in article.get("claims") or []
             if isinstance(c, dict) and isinstance(c.get("claim"), str)
             for i in (c.get("supporting_source_ids") or [])[:1] if i in by_id]
    texts += [(s["notes"], s["url"]) for s in sources if isinstance(s.get("notes"), str)]
    rxs = [rx for _, _, rx in _MARKS] + [_FOOD[2]]
    for text, url in texts:
        host = (urllib.parse.urlsplit(url).hostname or "").removeprefix("www.")
        if not host or ("." + host).endswith(tuple("." + h for h in _GENERAL_HOSTS)):
            continue
        page = re.search(r"/(?:dp|gp/product)/([A-Za-z0-9]{10})", url)
        if page and page.group(1).upper() != asin.upper():      # 別の商品のページ
            continue
        for sentence in re.split(r"[。\n]", text):
            if _NOT_ACQUIRED.search(sentence) or _GENERAL.search(sentence):
                continue
            for part in re.split(r"、(?![^（「]*[）」])", sentence):
                part = _tidy(part, rxs)
                # 「ASTM」のような名前だけでは、合っているのかが分からない
                if (len(part) <= _SAID_MAX and any(rx.search(part) for rx in rxs)
                        and not re.fullmatch(r"[A-Za-z0-9 -]+", part)):
                    return {"text": part, "url": url, "host": host}
    return None


def _tidy(part: str, rxs: list[re.Pattern[str]]) -> str:
    part = _TAIL.sub("", part).strip(" 　・")
    for rx, to in _CLEAN:
        part = rx.sub(to, part)
    # 商品名の丸写しや引用の並びからは、規格の名前が入った 1 つだけを取る
    pieces = re.findall(r"「([^」]*)」", part) if part.endswith("」") else part.split() if len(part.split()) > 2 else []
    return next((p for p in pieces if any(rx.search(p) for rx in rxs)), part).strip(" 　・")


def view(article: dict[str, Any]) -> dict[str, Any] | None:
    """``{"marks": [{label, url, host}], "food": {...} | None, "said": {...} | None}``。無ければ None。"""
    product = article.get("product") if isinstance(article.get("product"), dict) else {}
    certs = {str(c).strip().upper() for c in product.get("certifications") or [] if c}
    marks = []
    for key, label, rx in _MARKS:
        found = _evidence(article, rx) if key in certs else None
        if found:
            marks.append({"label": label, **found})
    food = _evidence(article, _FOOD[2]) if _FOOD[0] in certs else None
    said = None if marks or food else _said(article)
    if not (marks or food or said):
        return None
    return {"marks": marks, "food": {"label": _FOOD[1], **food} if food else None, "said": said}


# 冒頭の文の決まり文句。「価格は…と手頃で、」に続けて、誰がどう評価したのかを示さずに書かれている
_PRAISE = re.compile(r"[^。]*安全(?:性|面)[^。、]{0,12}(?:評価され|評価でき|高い評価を|評価を得)[^。]*。")


def drop_unsupported_praise(article: dict[str, Any], words: dict[str, Any] | None) -> bool:
    """冒頭の「〜の安全性も購入者から高く評価されています。」を外す (その場で書き換える)。

    認証を確かめた品 (``words["marks"]``) では残す。レビューの要約 (review_signals) と、誰の評価かを
    書いてある文 (「〜のレビューでも」など) は触らない。冒頭がこの文だけなら残す。
    """
    narrative = article.get("narrative")
    lead = narrative.get("lead") if isinstance(narrative, dict) else None
    if not isinstance(lead, str) or (words and words["marks"]):
        return False
    rest = _PRAISE.sub(lambda m: m.group(0) if re.search(r"レビュー|サイト|ブログ|[」』]", m.group(0)) else "", lead)
    if rest == lead or not rest.strip():
        return False
    narrative["lead"] = rest.strip()
    return True


def mark_names(article: dict[str, Any]) -> list[str]:
    """確かめた認証の短い名前 (診断が「安全・安心」で優先するのに使う)。"""
    return [re.sub(r"（.*", "", m["label"]) for m in (view(article) or {"marks": []})["marks"]]
