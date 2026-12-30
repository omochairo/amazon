"""「どこで買える？」の答えを 1 行にする (navi-brain#301)。

題で「どこで買える？」と約束しているページで、手元の記録だけから答えを組み立てる。

  build        ページの上のほうに出す行 (在庫あり・在庫切れ・見つからない店・定価・確認した日)
  description  検索結果に出る説明文。同じ答えに、書き手の説明文の先頭を足す
  list_price   記事に書かれた定価。1 つに決まらないときは出さない

文は決まった形だけで、AI には書かせない。店に JAN コードで聞いて出品が無かったことは
「見つからない」と書く (JAN を書いていない出品はこの方法で見つけられないので、「取扱なし」とは書かない)。
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Iterator, Optional

import buy_offer_rules as rules
import price_box
import store_list
from price_chart import md

_JST = timezone(timedelta(hours=9))
_MALL_SHORT = {"rakuten": "楽天", "yahoo": "Yahoo!"}

MAX_DESCRIPTION = 120
MAX_SHOPS = 3

# ------------------------------------------------------------------ 定価

_PRICE = r"(税込\s*)?([1-9][\d,]{2,6})\s*円\s*([（(]税込[）)])?"
_MSRP_RE = re.compile(r"希望小売価格(?:は|が|の|：|:|\s)*" + _PRICE)
_TEIKA_RE = re.compile(r"定価(?:は|が|の|：|:|\s)*" + _PRICE)
# 直後がこれなら、その商品 1 つの定価ではない (幅・差額・税抜)
_NOT_ONE_RE = re.compile(r"^\s*(?:ずつ|前後|程度|くらい|ほど|台|以上|以下|未満|から|〜|～|相当|引き|オフ|OFF|割|値引|安|高|差|分"
                         r"|[（(]?税[抜別]|[+＋]\s*税)")
_UNIT_RATIO = 5
# この商品のことを書く欄だけを見る (比較・関連・出典の欄にはほかの商品の定価が入る)
_OWN_KEYS = ("product", "technical_specs", "claims", "faq", "faq_extended", "narrative", "story", "review_signals",
             "persona_fit", "editorial_comment", "meta_description")


def _texts(obj: Any) -> Iterator[str]:
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from _texts(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _texts(v)


def list_price(data: dict[str, Any]) -> dict[str, Any] | None:
    """{"yen": 7480, "tax": True}。メーカー希望小売価格を先に見て、無ければ「定価」。

    記事の中で値段が 2 通りあるときは、どちらがこの商品のものか決められないので出さない。
    """
    texts = list(_texts([data.get(k) for k in _OWN_KEYS]))
    for pattern in (_MSRP_RE, _TEIKA_RE):
        found: dict[int, bool] = {}
        for t in texts:
            for m in pattern.finditer(t):
                if _NOT_ONE_RE.match(t[m.end():]):
                    continue
                yen = int(m.group(2).replace(",", ""))
                found[yen] = found.get(yen, False) or bool(m.group(1) or m.group(3))
        if len(found) == 1:
            yen, tax = next(iter(found.items()))
            # 1 袋の定価と箱売りの出品のように、単位が違うものは出さない
            sold = [rules.entry_price(e) for e in price_box._entries(data).values() if rules.entry_price(e) > 0]
            if sold and not yen / _UNIT_RATIO <= min(sold) <= yen * _UNIT_RATIO:
                return None
            return {"yen": yen, "tax": tax}
        if found:
            return None
    return None


# ------------------------------------------------------------------ 店

def _label(names: list[tuple[str, str]]) -> str:
    """[(店, モール)] → 「トイザらス（楽天・Yahoo!）・Amazon」。同じ店は 1 つにまとめる。"""
    malls: dict[str, list[str]] = {}
    for name, mall in names:
        malls.setdefault(name, [])
        if mall and mall not in malls[name]:
            malls[name].append(mall)
    return "・".join(n + (f"（{'・'.join(m)}）" if m else "") for n, m in malls.items())


def _malls(data: dict[str, Any], stock: dict[str, Any] | None, checked: Callable[[str, dict], Optional[str]],
           stores: tuple[store_list.Store, ...]) -> tuple[list[dict[str, Any]], set[str]]:
    """価格カードの 3 店。同じ商品と確かめられた出品だけ。"""
    out, shown = [], set()
    for key, e in price_box._entries(data).items():
        if not rules.entry_is_direct(e) or e.get("verified") is False or e.get("discontinued"):
            continue
        day = checked(key, e)
        if key == "amazon":
            # 在庫の文言が読めていないか古いときは、在庫のことは言わない (#7953)
            word = price_box.amazon_word(e.get("availability"))
            if not word or not stock or stock.get("stale"):
                continue
            if word["state"] != "oos" and rules.entry_price(e) <= 0:
                continue        # 中古だけ・値段が取れていない。新品を買えるとは言えない
            row = {"name": "Amazon", "mall": "", "day": stock.get("day") or day,
                   "state": {"oos": "oos", "preorder": "preorder"}.get(word["state"], "in")}
        else:
            if rules.entry_price(e) <= 0:
                continue
            store = store_list.store_of(e.get("url") or "", stores)
            if store:
                shown.add(store.key)
            row = {"name": store.name if store else price_box.NAMES[key],
                   "mall": _MALL_SHORT[key] if store else "", "day": day,
                   "state": "oos" if rules.entry_out_of_stock(key, e) else "in"}
        if row["day"]:
            out.append({**row, "url": e["url"]})
    return out, shown


def _missing(offers: dict[str, dict] | None, shown: set[str], now: datetime,
             stores: tuple[store_list.Store, ...]) -> list[dict[str, Any]]:
    """JAN コードで聞いて出品が無かった店。1 店ずつ聞いている店 (find: own) だけ。

    同じ店のどちらかのモールに出品があれば、「見つからない」とは言わない。
    """
    rows, has = [], {s.name for s in stores if s.key in shown}
    for s in stores:
        rec = offers.get(s.key) if isinstance(offers, dict) else None
        if s.find != store_list.FIND_OWN or not isinstance(rec, dict):
            continue
        if rec.get("status") == "found":
            has.add(s.name)
        at = price_box._parse(rec.get("checked_at"))
        if rec.get("status") == "missing" and at and now - at <= timedelta(days=price_box.STORE_MAX_AGE_DAYS):
            rows.append({"name": s.name, "mall": _MALL_SHORT.get(s.mall, ""), "state": "missing", "url": None,
                         "day": at.astimezone(_JST).date().isoformat()})
    return [r for r in rows if r["name"] not in has]


_GROUPS = (("in", "🟢", "在庫あり"), ("preorder", "🗓️", "予約受付中"), ("oos", "🔴", "在庫切れ"),
           ("missing", "🔍", "見つからない"))


def build(data: dict[str, Any], offers: dict[str, dict] | None, stock: dict[str, Any] | None,
          checked: Callable[[str, dict], Optional[str]], now: datetime | None = None,
          stores: tuple[store_list.Store, ...] | None = None) -> dict[str, Any] | None:
    """答えの行。店のことが 1 つも言えないときは None (定価だけでは「どこで」の答えにならない)。

    ``stock`` は最後に Amazon の在庫の文言を読めた観測 (build_post._last_stock)。
    """
    now = now or datetime.now(timezone.utc)
    now = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    stores = store_list.load() if stores is None else stores
    today = now.astimezone(_JST).date()
    rows, shown = _malls(data, stock, checked, stores)
    for r in price_box._store_rows(offers, shown, now, stores):
        if r["word"]:
            rows.append({"name": r["name"], "mall": {"楽天市場": "楽天"}.get(r["mall"], r["mall"]), "url": r["url"],
                         "day": r["day"], "state": "oos" if r["oos"] else "in"})
    rows += _missing(offers, shown, now, stores)
    if not rows:
        return None
    groups = []
    for state, icon, word in _GROUPS:
        hit = [r for r in rows if r["state"] == state]
        if hit:
            groups.append({"state": state, "icon": icon, "word": word,
                           "text": _label([(r["name"], r["mall"]) for r in hit]),
                           "shops": [{**r, "label": _label([(r["name"], r["mall"])])} for r in hit]})
    days = sorted(r["day"] for r in rows)
    price = list_price(data)
    return {"groups": groups, "today": today, "checked": _span(days[0], days[-1], today),
            "has_amazon": any(r["name"] == "Amazon" for r in rows),
            "none_in_stock": not any(g["state"] in ("in", "preorder") for g in groups),
            "list_price": f"{price['yen']:,}円" + ("（税込）" if price["tax"] else "") if price else ""}


def _span(first: str, last: str, today: date) -> str:
    return md(first, today) if first == last else f"{md(first, today)}〜{md(last, today)}"


# ------------------------------------------------------------------ 説明文

def _some(rows: list[dict[str, Any]]) -> str:
    """説明文に入る長さにした店の名前 (MAX_SHOPS 店まで。残りは「など」)。"""
    names = list(dict.fromkeys(r["name"] for r in rows))
    kept = set(names[:MAX_SHOPS])
    return _label([(r["name"], r["mall"]) for r in rows if r["name"] in kept]) + ("など" if len(names) > MAX_SHOPS else "")


def description(name: str, ans: dict[str, Any] | None, original: str) -> str | None:
    """検索結果に出る説明文。答えが無いときは None (書き手の説明文のまま)。

    「見つからない」店は、Amazon ですぐ買えない品だけに書く (店を探し回るのはそういう品で、
    ほかの品では買える店の答えのじゃまになる。ページの中の行にはどの品でも出る)。
    """
    if not ans or not name:
        return None
    by = {g["state"]: g["shops"] for g in ans["groups"]}
    used, parts = [], []
    amazon_ok = any(r["name"] == "Amazon" for r in by.get("in", []))
    for state, tail in (("in", "に在庫あり"), ("preorder", "で予約受付中"), ("oos", "は在庫切れ"),
                        ("missing", "では見つかりません")):
        rows = by.get(state)
        if rows and not (state == "missing" and amazon_ok):
            parts.append(_some(rows) + tail)
            used += rows
    if not used:
        return None
    days = sorted(r["day"] for r in used)
    text = f"{name}は、{'。'.join(parts)}（{_span(days[0], days[-1], ans['today'])}確認）。"
    if ans["list_price"]:
        text += f"定価は{ans['list_price']}。"
    for t in re.findall(r"[^。！？]+[。！？]", original or ""):      # 半角の ! は「Yahoo!」にあるので区切りにしない
        if len(text) + len(t) > MAX_DESCRIPTION:
            break
        text += t
    return text
