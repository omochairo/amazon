"""「どこで買える？」の答えの行と説明文 (scripts/store_answer.py・navi-brain#301)。

守ること:
  - 記録に無いことは言わない。古い在庫・同じ商品と確かめていない出品は入れない
  - 店に聞いて出品が無いことは「見つからない」まで。「取扱なし」とは書かない
  - 定価は、記事の中で 1 つに決まるときだけ
"""
from __future__ import annotations

import pathlib
import sys
from datetime import datetime, timezone

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

import store_answer as sa  # noqa: E402
import store_list  # noqa: E402

NOW = datetime(2026, 12, 30, 3, 0, tzinfo=timezone.utc)
STORES = store_list.parse({"stores": [
    {"key": "t_r", "name": "トイザらス", "mall": "rakuten", "code": "toysrus", "find": "own"},
    {"key": "t_y", "name": "トイザらス", "mall": "yahoo", "code": "toysrus-babierus", "find": "own"},
    {"key": "b_r", "name": "ビックカメラ", "mall": "rakuten", "code": "biccamera", "find": "jan"},
]})
A = {"price": 7480, "url": "https://www.amazon.co.jp/dp/B0X/", "availability": "在庫あり。"}
R = {"price": 8000, "url": "https://item.rakuten.co.jp/shop/x/", "verified": True, "availability": "instock"}
STOCK = {"avail": "在庫あり。", "day": "2026-12-30", "stale": False}


def _data(a=None, r=None, y=None, **extra):
    return {"product": {"name": "剣", "prices": {"amazon": a or {}, "rakuten": r or {}, "yahoo": y or {}}}, **extra}


def _rec(status, day="2026-12-29", **kw):
    return {"status": status, "checked_at": f"{day}T03:00:00+00:00", "jan": "1", **kw}


def _found(avail="instock", **kw):
    return _rec("found", price=7480, url="https://item.rakuten.co.jp/biccamera/1/", availability=avail, **kw)


def _build(data, offers=None, stock=STOCK):
    return sa.build(data, offers, stock, lambda _k, e: e.get("day", "2026-12-30"), now=NOW, stores=STORES)


def _groups(ans):
    return {g["state"]: g["text"] for g in ans["groups"]}


def test_groups_stores_by_state():
    ans = _build(_data(dict(A, availability="現在在庫切れです。"), R),
                 {"b_r": _found("outofstock"), "t_r": _rec("missing"), "t_y": _rec("missing")})
    assert _groups(ans) == {"in": "楽天市場", "oos": "Amazon・ビックカメラ（楽天）", "missing": "トイザらス（楽天・Yahoo!）"}
    assert ans["checked"] == "12/29〜12/30" and not ans["none_in_stock"]


def test_nothing_in_stock_is_said():
    assert _build(_data(dict(A, availability="現在在庫切れです。")))["none_in_stock"]


@pytest.mark.parametrize("data, stock", [
    (_data(A), dict(STOCK, stale=True)),
    (_data(A), None),
    (_data(dict(A, availability=None)), STOCK),
    (_data(dict(A, price=0, used_price=3000)), STOCK),
    (_data(r=dict(R, verified=False)), STOCK),
    (_data(r=dict(R, price=0)), STOCK),
    (_data(r=dict(R, is_search=True)), STOCK),
])
def test_unsure_offers_say_nothing(data, stock):
    assert _build(data, stock=stock) is None


def test_old_store_records_are_dropped():
    assert _build(_data(), {"t_r": _rec("missing", "2026-12-10"), "b_r": _found(day="2026-12-10")}) is None


def test_missing_is_not_said_when_the_store_sells_it_elsewhere():
    ans = _build(_data(), {"t_r": _found(), "t_y": _rec("missing")})
    assert _groups(ans) == {"in": "トイザらス（楽天）"}
    shown = dict(R, url="https://item.rakuten.co.jp/toysrus/1/")
    assert _groups(_build(_data(r=shown), {"t_r": _rec("missing"), "t_y": _rec("missing")})) == {"in": "トイザらス（楽天）"}


@pytest.mark.parametrize("text, want", [
    ("メーカー希望小売価格は7,480円（税込）です。別売りの剣の定価は7,920円です。", {"yen": 7480, "tax": True}),
    ("定価800円、カード付き。", {"yen": 800, "tax": False}),
    ("メーカー希望小売価格は税込4,290円です。", {"yen": 4290, "tax": True}),
    ("定価は1,400円、もう 1 つの定価は1,980円。", None),
    ("定価は1,400円ずつ。", None),
    ("値段は 1,400円。", None),
    ("定価の500円引きです。", None),
    ("定価は7,000円（税抜）です。", None),
    ("定価が3000円未満で手頃。", None),
])
def test_list_price(text, want):
    assert sa.list_price({"meta_description": text}) == want


def test_list_price_ignores_other_items_and_other_units():
    assert all(sa.list_price({k: [{"text": "定価は1,400円"}]}) is None
               for k in ("competitive_analysis", "next_products", "sources", "source_highlights"))
    assert sa.list_price(_data(dict(A, price=5782), meta_description="希望小売価格は240円(税込)です")) is None


def test_description():
    ans = _build(_data(dict(A, availability="現在在庫切れです。"), R, meta_description="定価は7,480円（税込）です"),
                 {"t_r": _rec("missing"), "t_y": _rec("missing")})
    d = sa.description("剣", ans, "剣の遊び方を解説します。" + "長い文" * 40 + "。")
    assert d == ("剣は、楽天市場に在庫あり。Amazonは在庫切れ。トイザらス（楽天・Yahoo!）では見つかりません"
                 "（12/29〜12/30確認）。定価は7,480円（税込）。剣の遊び方を解説します。")
    assert "取扱" not in d and sa.description("剣", None, "x") is None


def test_description_leaves_out_missing_stores_when_amazon_has_it():
    ans = _build(_data(A), {"t_r": _rec("missing"), "t_y": _rec("missing")})
    assert sa.description("剣", ans, "") == "剣は、Amazonに在庫あり（12/30確認）。"


def test_card_without_a_price_does_not_hide_the_store_record():
    card = dict(R, price=0, url="https://item.rakuten.co.jp/biccamera/1/")
    assert _groups(_build(_data(r=card), {"b_r": _found()})) == {"in": "ビックカメラ（楽天）"}


def test_description_keeps_yahoo_and_shortens_many_stores():
    ans = _build(_data(A, R), {"b_r": _found(), "t_r": _found()})
    assert sa.description("剣", ans, "楽天とYahoo!ショッピングで比べます。") == (
        "剣は、Amazon・楽天市場・トイザらス（楽天）などに在庫あり（12/29〜12/30確認）。楽天とYahoo!ショッピングで比べます。")
