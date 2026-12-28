"""商品ページの「価格を比べる」の欄に出す言葉と行を作る (K の決定 2026-12-27)。

  answer      いちばん安い店と、ほかの店との差。検索して来た人への答え
  low_stock   「🔥 Amazon 残り9点（12/24 確認）」。急ぐ理由になるので、日付を添えて必ず出す
  cards       価格カードに足す 店の名前・在庫の言葉・確認した日
  table       お店の表。カードの 3 店のほかに店があるときだけ出す
  in_store    実店舗で探すときに伝えるもの (JAN コードと商品名)

文は決まった形だけで、AI には書かせない。分からないことは書かない (「不明」とも書かない)。
"""
from __future__ import annotations

import json
import pathlib
import re
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Optional

import buy_offer_rules as rules
import stock_status
import store_list
from price_chart import md, yen
from where_to_buy_format import STICKY_LAST_SEEN as LAST_SEEN

NAMES = {"amazon": "Amazon", "rakuten": "楽天市場", "yahoo": "Yahoo!"}
CARD_NAMES = {"amazon": "Amazon", "rakuten": "楽天市場", "yahoo": "Yahoo!ショッピング"}

# 店の値段どうしを引き算してよい条件。外れたら差は書かず、いちばん安い店だけを言う
_COMPARE_DAYS = 7           # 確かめた日がこれより離れていたら比べない
_COMPARE_RATIO = 2          # 2 倍以上ひらくのは、入り数やセットの違いのことが多い
_AMAZON_FREE_SHIPPING = 3500  # これ未満の Amazon は、会員でない人に送料がかかる
_SMALL_DIFF = 500

STORE_MAX_AGE_DAYS = 14     # 確かめてからこれを超えた店の記録は表に出さない (#12305 の K の決定 A と同じ)

_SHIP_RE = re.compile(r"(\d+)\s*[~〜～\-−]\s*(\d+)\s*(日|週間|[かヶカケ]月)以内に発送")
_RELEASE_RE = re.compile(r"(\d{4})年\s*(\d{1,2})月\s*(\d{1,2})日")


def amazon_word(avail: Any, today: date | None = None) -> dict[str, Any] | None:
    """Amazon の在庫の文言を、カードに入る短い言葉にする。読めない文言は None (何も主張しない)。"""
    state, remaining = stock_status.classify_availability(avail)
    if state == stock_status.STATE_LOW_STOCK:
        return {"state": "low", "icon": "🔥", "word": f"残り{remaining}点" if remaining else "残りわずか"}
    if state == stock_status.STATE_DELAYED:
        m = _SHIP_RE.search(avail)
        unit = "か月" if m and m.group(3).endswith("月") else m and m.group(3)
        return {"state": "ship", "icon": "🟢", "word": f"{m.group(1)}〜{m.group(2)}{unit}で発送" if m else "在庫あり"}
    if state == stock_status.STATE_PREORDER:
        m = _RELEASE_RE.search(avail)
        day = md("{}-{:0>2}-{:0>2}".format(*m.groups()), today) if m else ""
        return {"state": "preorder", "icon": "🗓️", "word": f"予約受付中・{day} 発売" if day else "予約受付中"}
    if state == stock_status.STATE_OUT_OF_STOCK:
        return {"state": "oos", "icon": "🔴", "word": "在庫切れ"}
    if state == stock_status.STATE_IN_STOCK:
        return {"state": "in", "icon": "🟢", "word": "在庫あり"}
    return None


def sync_stock(entry: dict[str, Any], last: dict[str, Any] | None, price_only: bool) -> None:
    """Amazon の在庫の文言を、最後に読めた観測にそろえる (``entry`` を書き換える)。

    値段は取れたのに在庫の文言が無い日がある。そのとき今までは、週 1 回の記録に残った古い文言
    (「残り13点」など) が、今日の値段の横に今日のことのように出ていた。
    ``price_only`` はその「値段だけ取れた日」。読めた観測が使えないとき
    (``stale``: 1 週間より前か、値段が付いているのに前は在庫切れ) は、何も言わない (#7953)。
    """
    if last and not last["stale"]:
        entry["availability"], entry["availability_day"] = last["avail"], last["day"]
    elif last or price_only:
        entry["availability"] = None


def stock_word(entry: dict[str, Any], price_day: str | None, today: date | None = None) -> dict[str, Any] | None:
    """在庫の言葉。値段と違う日に見たものなら、その日も添える (「残り9点（12/24）」)。"""
    w = amazon_word(entry.get("availability"), today)
    day = entry.get("availability_day")
    if w and day and price_day and day != price_day:
        w["word"] += f"（{md(day, today)}）"
    return w


def stock_note(entry: dict[str, Any], last: dict[str, Any] | None, price_day: str | None,
               today: date | None = None) -> str:
    """買い時の目盛りの日付 (値段を見た日) に添える在庫の言葉。"""
    w, day = amazon_word(entry.get("availability"), today), entry.get("availability_day")
    if w:
        return w["word"] if not day or day == price_day else f"{LAST_SEEN} {md(day, today)}（{w['word']}）"
    return f"{LAST_SEEN} {md(last['day'], today)} が最後" if last and last["day"] else ""


def _ja(name: str, tail: str) -> str:
    """店の名前と助詞をつなぐ。英字の側だけ半角を空ける (「は Amazon の」「は楽天市場の」)。"""
    return (" " if name[0].isascii() else "") + name + (" " if name[-1].isascii() else "") + tail


def _entries(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    prices = (data.get("product") or {}).get("prices")
    prices = prices if isinstance(prices, dict) else {}
    return {k: prices[k] if isinstance(prices.get(k), dict) else {} for k in NAMES}


def _buyable(key: str, e: dict[str, Any]) -> bool:
    return rules.entry_price(e) > 0 and rules.entry_is_direct(e) and not rules.entry_out_of_stock(key, e)


def _join(names: list[str]) -> str:
    return "・".join(names)


# ------------------------------------------------------------------ 答えの文

def _why_not(entries: dict[str, dict[str, Any]], keys: list[str]) -> str:
    """買えるのを確かめられなかった店の理由。同じ理由の店はまとめる。"""
    groups: dict[str, list[str]] = {}
    for k in keys:
        e = entries[k]
        if e.get("discontinued"):
            why = "は取り扱いが終わっています。"
        elif e.get("used_price") and not rules.entry_price(e):
            why = "は新品が無く、中古だけです。"
        elif rules.entry_is_direct(e) and rules.entry_out_of_stock(k, e):
            why = "は在庫切れです。"
        elif rules.entry_price(e) > 0 and e.get("verified") is False:
            why = "の値段は、同じ商品か確かめられていません。"
        elif rules.entry_is_direct(e):
            why = "の値段は、販売ページで見られます。"
        else:
            why = "では同じ商品が見つかっていません。"
        groups.setdefault(why, []).append(NAMES[k])
    return "".join(_ja(_join(n), why).lstrip() for why, n in groups.items())


def _ships_free(key: str, e: dict[str, Any]) -> bool:
    return bool(e.get("free_shipping")) or (key == "amazon" and rules.entry_price(e) >= _AMAZON_FREE_SHIPPING)


def _comparable(best: str, other: str, entries: dict[str, dict[str, Any]],
                checked: Callable[[str, dict], Optional[str]]) -> bool:
    b, o = entries[best], entries[other]
    pb, po = rules.entry_price(b), rules.entry_price(o)
    if po >= pb * _COMPARE_RATIO:
        return False
    if not _ships_free(best, b) and not (best == "amazon" and po - pb >= _SMALL_DIFF):
        return False
    db, do = checked(best, b), checked(other, o)
    return bool(db and do) and abs((date.fromisoformat(db) - date.fromisoformat(do)).days) <= _COMPARE_DAYS


def answer(data: dict[str, Any], checked: Callable[[str, dict], Optional[str]]) -> str:
    """価格の欄の最初の 1〜2 文 (HTML)。``checked`` は店の値段を取った日 (build_post._price_checked_on)。"""
    entries = _entries(data)
    ok = sorted((k for k in NAMES if _buyable(k, entries[k])),
                key=lambda k: rules.entry_price(entries[k]))
    rest = [k for k in NAMES if k not in ok]
    if not ok:
        return "いま買える店が見つかっていません。" + _why_not(entries, rest)
    best = rules.entry_price(entries[ok[0]])
    if len(ok) == 1:
        k = ok[0]
        return (f"いま買えるのは<strong>{_ja(NAMES[k], 'の')} {yen(best)}</strong>です。"
                + _why_not(entries, rest))
    # Amazon で買えないことは、店を選ぶ人の答えに要る。見つからなかった店はカードに出ている
    tail = _why_not(entries, ["amazon"]) if "amazon" in rest and entries["amazon"].get("url") else ""
    win = [k for k in ok if rules.entry_price(entries[k]) == best]
    if len(win) == len(ok):
        names = _join([NAMES[k] for k in ok])
        return (f"<strong>どの店も同じ {yen(best)}</strong>です（{names}）。" if len(ok) == 3
                else f"{_ja(names, 'は').lstrip()}、<strong>どちらも同じ {yen(best)}</strong>です。") + tail
    # 「同じ商品か確かめられていない」もっと安い値段がカードに出ているときは、確かめた中での話だと言う
    cheaper_unsure = any(0 < rules.entry_price(entries[k]) < best and not entries[k].get("discontinued")
                         and entries[k].get("verified") is False for k in rest)
    lead = "同じ商品と確かめられた中で、いちばん安いのは" if cheaper_unsure else "いちばん安いのは"
    diffs: dict[int, list[str]] = {}
    for k in ok:
        if k not in win and all(_comparable(w, k, entries, checked) for w in win):
            diffs.setdefault(rules.entry_price(entries[k]) - best, []).append(NAMES[k])
    than = "、".join(f"{_ja(_join(names), 'より').lstrip()} {yen(d)}" for d, names in diffs.items())
    ship = "（送料別）" if win == ["rakuten"] and entries["rakuten"].get("free_shipping") is False else ""
    return (f"{lead}<strong>{_ja(_join([NAMES[k] for k in win]), 'の')} {yen(best)}</strong>{ship}。"
            + (f"{than}安く買えます。" if than else "") + tail)


# ------------------------------------------------------------------ 残り n 点・品切れ

def low_stock(data: dict[str, Any], obs: dict[str, Any] | None, today: date | None = None) -> dict[str, Any] | None:
    """冒頭の箱の下の 1 行。``obs`` は {"avail", "day", "stale"} (最後に在庫の文言を読めた観測)。
    1 週間より前の観測では何も言わない (#7953)。"""
    if not obs or obs.get("stale"):
        return None
    w = amazon_word(obs.get("avail"), today)
    if not w or w["state"] not in ("low", "oos"):
        return None
    e = _entries(data)["amazon"]
    when = f"（{md(obs['day'], today)} 確認）" if obs.get("day") else ""
    if w["state"] == "low":
        return {"kind": "low", "text": f"🔥 Amazon {w['word']}{when}",
                "url": e.get("url") if rules.entry_is_direct(e) else None}
    return {"kind": "oos", "text": f"🔴 Amazon は在庫切れ{when}", "url": None}


# ------------------------------------------------------------------ カード

def cards(data: dict[str, Any], checked: Callable[[str, dict], Optional[str]],
          today: date | None = None) -> dict[str, dict[str, Any]]:
    out = {}
    for key, e in _entries(data).items():
        store = store_list.store_of(e.get("url") or "") if key != "amazon" and rules.entry_is_direct(e) else None
        day = checked(key, e) if rules.entry_is_priced(e) or e.get("used_price") else None
        out[key] = {"store": f"{store.name} {CARD_NAMES[key]}店" if store else None,
                    "checked": md(day, today) if day else None,
                    "word": stock_word(e, day, today) if key == "amazon" else None}
    if rules.entry_out_of_stock("amazon", _entries(data)["amazon"]):
        # 在庫切れのカードに消し線で出す「最後の値段」は、グラフの文と同じ記録から取る
        out["amazon"]["last_price"] = (data.get("price_history") or {}).get("latest_price")
    return out


# ------------------------------------------------------------------ お店の表

_MALL_WORDS = {"instock": "在庫あり", "outofstock": "在庫切れ"}


def _parse(ts: Any) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _store_rows(offers: dict[str, dict] | None, shown: set[str], now: datetime,
                stores: tuple[store_list.Store, ...]) -> list[dict[str, Any]]:
    """記録 (data/raw/store_offers.json) にある店の行。

    見つからなかった店の行は出さない (「取扱なし」とは書かない。JAN を商品ページに書いていない
    出品は見つけられないため)。カードの出品がその店のときも重ねない。
    """
    rows = []
    for s in stores:
        rec = offers.get(s.key) if isinstance(offers, dict) else None
        if not isinstance(rec, dict):
            continue
        at = _parse(rec.get("checked_at"))
        price = rec.get("price")
        if (s.key in shown or rec.get("status") != "found" or not rec.get("url") or type(price) is not int
                or price <= 0 or at is None or now - at > timedelta(days=STORE_MAX_AGE_DAYS)):
            continue
        rows.append({"name": s.name, "mall": NAMES.get(s.mall, ""), "price": price, "url": rec["url"],
                     "oos": rec.get("availability") == "outofstock", "word": _MALL_WORDS.get(rec.get("availability")),
                     "day": at.astimezone(timezone(timedelta(hours=9))).date().isoformat()})
    return rows


def table(data: dict[str, Any], offers: dict[str, dict] | None, checked: Callable[[str, dict], Optional[str]],
          now: datetime | None = None, stores: tuple[store_list.Store, ...] | None = None) -> list[dict[str, Any]]:
    """お店の表の行。買える店を安い順に、品切れは後ろ。カードの店しか無いときは空 (表を出さない)。"""
    now = now or datetime.now(timezone.utc)
    now = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    stores = store_list.load() if stores is None else stores
    today = now.astimezone(timezone(timedelta(hours=9))).date()
    rows, shown = [], set()
    for key, e in _entries(data).items():
        if rules.entry_price(e) <= 0 or not rules.entry_is_direct(e):
            continue
        store = store_list.store_of(e.get("url") or "", stores)
        if store:
            shown.add(store.key)
        word = (stock_word(e, checked(key, e), today) or {}).get("word") if key == "amazon" else \
            _MALL_WORDS.get(e.get("availability"))
        rows.append({"name": store.name if store else CARD_NAMES[key], "mall": NAMES[key] if store else "",
                     "price": rules.entry_price(e), "url": e["url"], "oos": rules.entry_out_of_stock(key, e),
                     "word": word, "day": checked(key, e)})
    extra = _store_rows(offers, shown, now, stores)
    if not extra:
        return []
    for r in rows + extra:
        r["word"] = r["word"] or ("在庫切れ" if r["oos"] else "")      # 読めなかった在庫は、何も書かない
        r["checked"] = md(r["day"], today) if r["day"] else ""
    return sorted(rows + extra, key=lambda r: (r["oos"], r["price"]))


# ------------------------------------------------------------------ 実店舗で探すとき

_TOYSRUS_SEARCH = "https://www.toysrus.co.jp/search/?q="


def load_jan(per_asin_root: pathlib.Path, asin: str) -> str:
    try:
        snap = json.loads((per_asin_root / asin / "amazon.json").read_text(encoding="utf-8"))
        jan = str(snap["item"].get("jan_code") or "").strip()
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return ""
    return jan if re.fullmatch(r"\d{8}|\d{12,14}", jan) else ""


def in_store(data: dict[str, Any], jan: str) -> dict[str, Any]:
    """``search``: 3 店のどこにも出品が無いときだけ、トイザらスの検索へのリンク (#5011 の K の決定)。"""
    product = data.get("product") or {}
    name = product.get("name") or ""
    found = any(rules.entry_is_direct(e) for e in _entries(data).values())
    return {"jan": jan, "name": product.get("name_full") or name,
            "search": None if found or not name else _TOYSRUS_SEARCH + urllib.parse.quote(name)}
