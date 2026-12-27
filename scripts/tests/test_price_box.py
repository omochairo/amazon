"""商品ページの「価格を比べる」の欄の言葉と行 (scripts/price_box.py)。

守ること:
  - 答えの文は、同じ商品と確かめた・買える店どうしだけで比べる。条件が違う値段は引き算しない
  - 在庫の言葉は見た日の日付と一緒に出す。1 週間より前の在庫を今のこととして言わない (#7953)
  - お店の表は、カードの 3 店のほかに店があるときだけ
"""
from __future__ import annotations

import pathlib
import re
import sys
from datetime import date, datetime, timedelta, timezone

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

import price_box as pb  # noqa: E402
import store_list  # noqa: E402

TODAY = date(2026, 12, 27)
NOW = datetime(2026, 12, 27, 3, 0, tzinfo=timezone.utc)
A = {"price": 17600, "url": "https://www.amazon.co.jp/dp/B0X/", "availability": "在庫あり。", "day": "2026-12-27"}
R = {"price": 19800, "url": "https://item.rakuten.co.jp/shop/x/", "verified": True, "free_shipping": True,
     "availability": "instock", "day": "2026-12-24"}
Y = {"price": 17820, "url": "https://store.shopping.yahoo.co.jp/shop/x.html", "verified": True, "free_shipping": True,
     "availability": "instock", "day": "2026-12-27"}
NONE = {"price": 0, "url": "https://search.rakuten.co.jp/search/mall/x/", "is_search": True}
TOYSRUS = "https://item.rakuten.co.jp/toysrus/1/"


def _data(a=None, r=None, y=None):
    return {"product": {"name": "虹色トンネル", "prices": {"amazon": a or {}, "rakuten": r or {}, "yahoo": y or {}}}}


def _day(_key, e):
    return e.get("day")


def _answer(*args):
    return re.sub(r"<[^>]+>", "", pb.answer(_data(*args), _day))


@pytest.mark.parametrize("prices, want", [
    ((A, R, Y), "いちばん安いのは Amazon の 17,600 円。Yahoo! より 220 円、楽天市場より 2,200 円安く買えます。"),
    ((A, dict(R, price=17820), Y), "いちばん安いのは Amazon の 17,600 円。楽天市場・Yahoo! より 220 円安く買えます。"),
    ((A, dict(R, price=17600), dict(Y, price=17600)), "どの店も同じ 17,600 円です（Amazon・楽天市場・Yahoo!）。"),
    ((A, dict(R, price=17600), NONE), "Amazon・楽天市場は、どちらも同じ 17,600 円です。"),
    ((A, NONE, NONE), "いま買えるのは Amazon の 17,600 円です。楽天市場・Yahoo! では同じ商品が見つかっていません。"),
    (({}, dict(R, price=1760, free_shipping=False), dict(Y, price=1800)),
     "いちばん安いのは楽天市場の 1,760 円（送料別）。"),                                   # 送料しだいで逆になる
    ((dict(A, availability="現在在庫切れです。"), R, Y),
     "いちばん安いのは Yahoo! の 17,820 円。楽天市場より 1,980 円安く買えます。Amazon は在庫切れです。"),
])
def test_answer(prices, want):
    assert _answer(*prices) == want


@pytest.mark.parametrize("other", [
    dict(R, price=40000),                     # 2 倍以上は、入り数やセットの違いのことが多い
    dict(R, day="2026-12-10"),                # 確かめた日が離れている
    dict(R, day=None),
])
def test_answer_does_not_subtract_unlike_prices(other):
    assert _answer(A, other, NONE) == "いちばん安いのは Amazon の 17,600 円。"


def test_answer_cheap_amazon_shipping():
    # 3,500 円未満の Amazon は送料がかかる人がいる。差が小さいときは「安く買える」と言わない
    small, rkt = dict(A, price=1000), dict(R, price=1300)
    assert _answer(small, rkt, NONE) == "いちばん安いのは Amazon の 1,000 円。"
    assert "300 円安く買えます" in _answer(dict(small, free_shipping=True), rkt, NONE)
    assert "600 円安く買えます" in _answer(small, dict(R, price=1600), NONE)


def test_answer_with_unverified_cheaper_price():
    got = _answer(A, dict(R, price=9000, verified=False), Y)
    assert got.startswith("同じ商品と確かめられた中で、いちばん安いのは Amazon の 17,600 円。")


def test_answer_when_nothing_can_be_bought():
    used = dict(A, price=0, used_price=5000)
    assert _answer(used, NONE, NONE) == ("いま買える店が見つかっていません。Amazon は新品が無く、中古だけです。"
                                         "楽天市場・Yahoo! では同じ商品が見つかっていません。")


@pytest.mark.parametrize("avail, word", [
    ("残り9点 ご注文はお早めに", "残り9点"), ("通常2～3日以内に発送します。", "2〜3日で発送"),
    ("通常1～2か月以内に発送します。", "1〜2か月で発送"), ("この商品の発売予定日は2027年1月24日です。", "予約受付中・1/24 発売"),
    ("在庫あり。", "在庫あり"), ("現在在庫切れです。", "在庫切れ"),
])
def test_amazon_word(avail, word):
    assert pb.amazon_word(avail, TODAY)["word"] == word


def test_amazon_word_unknown_says_nothing():
    assert pb.amazon_word(None) is None and pb.amazon_word("謎の文言") is None


def test_low_stock_line_always_has_the_date():
    low = pb.low_stock(_data(A), {"avail": "残り9点 ご注文はお早めに", "day": "2026-12-24", "stale": False}, TODAY)
    assert low == {"kind": "low", "text": "🔥 Amazon 残り9点（12/24 確認）", "url": A["url"]}
    oos = pb.low_stock(_data(A), {"avail": "現在在庫切れです。", "day": "2026-12-27", "stale": False}, TODAY)
    assert oos == {"kind": "oos", "text": "🔴 Amazon は在庫切れ（12/27 確認）", "url": None}
    for obs in (None, {"avail": "在庫あり。", "day": "2026-12-27", "stale": False},
                {"avail": "残り1点 ご注文はお早めに", "day": "2026-11-01", "stale": True}):
        assert pb.low_stock(_data(A), obs, TODAY) is None


def test_stock_is_shown_with_the_day_it_was_seen():
    # 値段は 12/27、在庫の文言は 12/24 にしか読めていない。古い記録の「残り13点」は使わない
    entry = dict(A, availability="残り13点 ご注文はお早めに")
    last = {"avail": "残り9点 ご注文はお早めに", "day": "2026-12-24", "stale": False}
    pb.sync_stock(entry, last, price_only=True)
    assert pb.stock_word(entry, "2026-12-27", TODAY)["word"] == "残り9点（12/24）"
    assert pb.stock_note(entry, last, "2026-12-27", TODAY) == "在庫の確認は 12/24（残り9点）"
    pb.sync_stock(entry, dict(last, day="2026-12-27"), price_only=False)
    assert pb.stock_word(entry, "2026-12-27", TODAY)["word"] == "残り9点"
    assert pb.stock_note(entry, last, "2026-12-27", TODAY) == "残り9点"


def test_old_stock_is_not_told_as_now():
    entry = dict(A, availability="残り13点 ご注文はお早めに")
    last = {"avail": "残り9点 ご注文はお早めに", "day": "2026-11-20", "stale": True}
    pb.sync_stock(entry, last, price_only=True)
    assert entry["availability"] is None
    assert pb.stock_note(entry, last, "2026-12-27", TODAY) == "在庫の確認は 11/20 が最後"
    assert pb.stock_note(entry, None, "2026-12-27", TODAY) == ""


def test_cards_name_the_store_and_last_price():
    data = _data(dict(A, price=6000, availability="現在在庫切れです。"), dict(R, url=TOYSRUS), Y)
    data["price_history"] = {"latest_price": 5180}
    c = pb.cards(data, _day, TODAY)
    assert c["rakuten"]["store"] == "トイザらス 楽天市場店" and c["rakuten"]["checked"] == "12/24"
    assert c["yahoo"]["store"] is None
    assert c["amazon"]["last_price"] == 5180


def _offer(price=7480, url=TOYSRUS, **kw):
    return {"status": "found", "price": price, "availability": "instock", "url": url,
            "checked_at": (NOW - timedelta(days=3)).isoformat(), **kw}


def test_table_only_when_there_is_another_store():
    data = _data(A, R, Y)
    assert pb.table(data, None, _day, NOW) == []
    rows = pb.table(data, {"toysrus_rakuten": _offer()}, _day, NOW)
    assert [(r["name"], r["mall"], r["price"]) for r in rows] == [
        ("トイザらス", "楽天市場", 7480), ("Amazon", "", 17600), ("Yahoo!ショッピング", "", 17820), ("楽天市場", "", 19800)]
    # 日付はその店を確かめた日。Amazon の日付を流用しない
    assert [r["checked"] for r in rows] == ["12/24", "12/27", "12/27", "12/24"]


def test_table_puts_out_of_stock_last():
    rows = pb.table(_data(A), {"toysrus_rakuten": _offer(availability="outofstock")}, _day, NOW)
    assert [(r["name"], r["word"]) for r in rows] == [("Amazon", "在庫あり"), ("トイザらス", "在庫切れ")]


@pytest.mark.parametrize("rec", [
    _offer(status="missing"), _offer(price=0), _offer(price="abc"), _offer(url=""), _offer(checked_at=None),
    _offer(checked_at=(NOW - timedelta(days=14, minutes=1)).isoformat()), _offer(price=True), "こわれた記録",
])
def test_table_hides_unusable_records(rec):
    assert pb.table(_data(A), {"toysrus_rakuten": rec}, _day, NOW) == []


def test_table_14_days_and_naive_now():
    rec = {"toysrus_rakuten": _offer(checked_at=(NOW - timedelta(days=14)).isoformat())}
    assert len(pb.table(_data(A), rec, _day, NOW)) == 2
    assert len(pb.table(_data(A), rec, _day, NOW.replace(tzinfo=None))) == 2


def test_table_does_not_repeat_the_card_store():
    wrapped = "https://hb.afl.rakuten.co.jp/x/?pc=https%3A%2F%2Fitem.rakuten.co.jp%2Ftoysrus%2F999%2F"
    assert pb.table(_data(A, dict(R, url=wrapped)), {"toysrus_rakuten": _offer()}, _day, NOW) == []


def test_table_shows_the_store_when_its_card_has_no_price():
    # カードの値段が古くて伏せてある日は、同じ店でも新しい記録の行を出す
    rows = pb.table(_data(A, dict(R, price=0, url=TOYSRUS)), {"toysrus_rakuten": _offer()}, _day, NOW)
    assert [r["name"] for r in rows] == ["トイザらス", "Amazon"]


def test_table_leaves_unread_stock_blank():
    rows = pb.table(_data(dict(A, availability=None), dict(R, availability=None)), {"toysrus_yahoo": _offer()}, _day, NOW)
    assert [(r["name"], r["word"]) for r in rows] == [("トイザらス", "在庫あり"), ("Amazon", ""), ("楽天市場", "")]


def test_store_without_a_mall_can_be_added_by_list_and_record():
    # 検索される店を後から足すとき: 一覧に 1 行と、記録 (値段・URL・確かめた日) があれば表に出る
    stores = store_list.parse({"stores": [{"key": "x", "name": "おもちゃの店", "words": ["おもちゃの店"]}]})
    rows = pb.table(_data(A), {"x": _offer(url="https://shop.example/1")}, _day, NOW, stores)
    assert [(r["name"], r["mall"]) for r in rows] == [("おもちゃの店", ""), ("Amazon", "")]


def test_in_store():
    got = pb.in_store(_data(A), "4904810123456")
    assert got == {"jan": "4904810123456", "name": "虹色トンネル", "search": None}
    # 3 店のどこにも無いときだけ、トイザらスの検索へのリンク
    assert pb.in_store(_data({}, NONE, NONE), "")["search"].startswith("https://www.toysrus.co.jp/search/")


@pytest.mark.parametrize("jan, want", [("4904810123456", "4904810123456"), (4904810123456, "4904810123456"),
                                       ("", ""), ("abc", ""), (None, "")])
def test_load_jan(tmp_path, jan, want):
    import json
    (tmp_path / "B0X").mkdir()
    (tmp_path / "B0X" / "amazon.json").write_text(json.dumps({"item": {"jan_code": jan}}), encoding="utf-8")
    assert pb.load_jan(tmp_path, "B0X") == want
    assert pb.load_jan(tmp_path, "B0NONE") == ""


# ---------------------------------------------------------------- お店の一覧

def test_real_store_list_is_valid():
    stores = store_list.load()
    assert {"toysrus_rakuten", "toysrus_yahoo"} <= {s.key for s in stores}
    codes = [(s.mall, s.code) for s in stores if s.mall]
    assert len(set(codes)) == len(codes)


@pytest.mark.parametrize("row", [
    {"key": "a", "name": "A", "mall": "rakuten"}, {"key": "a", "name": "A", "mall": "ebay", "code": "x"},
    {"key": "a", "name": "A", "find": "maybe"}, {"key": "a", "name": "A", "mall": "yahoo", "code": "x", "find": "jan"},
])
def test_store_list_mistakes_stop_the_build(row):
    with pytest.raises(ValueError):
        store_list.parse({"stores": [row]})
    with pytest.raises(ValueError):
        store_list.parse({"stores": [{"key": "a", "name": "A"}, {"key": "a", "name": "B"}]})
