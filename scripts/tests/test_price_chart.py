"""商品ページの「値段の動き」のグラフ (scripts/price_chart.py)。"""
from __future__ import annotations

import json
import pathlib
import sys
from datetime import date, datetime, timedelta, timezone

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

import build_post  # noqa: E402
import price_chart  # noqa: E402

END = datetime.now(timezone.utc).replace(hour=3, minute=0, second=0, microsecond=0)


def _history(tmp_path, *recs):
    """recs は (何日前, 値段)。値段 None は在庫切れ。"""
    with open(tmp_path / "B0X.jsonl", "w", encoding="utf-8") as f:
        for ago, price in recs:
            f.write(json.dumps({"ts": (END - timedelta(days=ago)).isoformat(), "source": "amazon", "price": price,
                                "availability": None if price else "現在在庫切れです。"}) + "\n")
    data = {"product": {"asin": "B0X"}}
    assert build_post._attach_price_history(data, tmp_path)
    return data["price_history"]


def _kinds(chart):
    return [m["kind"] for m in chart["marks"]]


def test_flat_price_is_one_sentence(tmp_path):
    c = _history(tmp_path, (30, 1500), (15, 1500), (0, 1500))["chart"]
    assert c["flat"] and c["text"] == "この 30 日、Amazon の値段は 1,500 円のまま動いていません"


def test_flat_price_with_out_of_stock_is_drawn(tmp_path):
    c = _history(tmp_path, (30, 1500), (20, None), (15, 1500), (0, 1500))["chart"]
    assert not c["flat"] and len(c["bands"]) == 1 and [t["kind"] for t in c["tiles"]] == ["now"]
    assert all(0 <= m["top"] <= 100 for m in c["marks"])


def test_headline_and_tiles(tmp_path):
    c = _history(tmp_path, (30, 1500), (15, 1900), (0, 1700))["chart"]
    assert c["headline"].endswith("より 200 円高い値段です") and c["tone"] == "usual"
    assert [(t["kind"], t["value"]) for t in c["tiles"]] == [("now", "1,700 円"), ("low", "1,500 円"), ("high", "1,900 円")]
    assert _kinds(c) == ["low", "high", "now"]
    low = _history(tmp_path, (30, 1900), (15, 1700), (0, 1500))["chart"]
    assert low["headline"] == "🏅 いまが、この 30 日でいちばん安い値段です" and low["tone"] == "low"
    high = _history(tmp_path, (30, 1500), (15, 1700), (0, 1900))["chart"]
    assert "いちばん高い値段です" in high["headline"] and _kinds(high) == ["low", "now"]


def test_marks_sit_on_the_line(tmp_path):
    c = _history(tmp_path, (30, 1500), (15, 1900), (0, 1700))["chart"]
    bottom, top = c["range"]
    low, high, now = c["marks"]
    for m, price in ((low, 1500), (high, 1900), (now, 1700)):
        assert abs(m["top"] - (top - price) / (top - bottom) * 100) < 0.11
    # 図の枠と線の座標も同じ縮尺か (最安の点の y が、枠の中の同じ割合の位置にある)
    x0, y0, w, h = map(float, c["view"].split())
    first = tuple(map(float, c["lines"][0]["points"].split()[0].split(",")))
    assert abs((first[1] - y0) / h * 100 - low["top"]) < 0.5 and low["left"] == 0 and first[0] == x0
    assert now["left"] == 100


def test_small_moves_are_not_blown_up(tmp_path):
    c = _history(tmp_path, (30, 10000), (15, 10050), (0, 10000))["chart"]
    bottom, top = c["range"]
    assert top - bottom >= 1000
    assert len(c["y"]) >= 3 and all(y["text"].replace(",", "").isdigit() for y in c["y"])


def test_out_of_stock_now(tmp_path):
    ph = _history(tmp_path, (30, 1500), (20, 1700), (15, 1900), (5, None), (0, None))
    c = ph["chart"]
    assert c["headline"].startswith("いまは在庫切れです。最後の値段は 1,900 円") and c["tiles"][0]["value"] == "在庫切れ"
    assert "now" not in _kinds(c)


def test_price_kept_while_out_of_stock(tmp_path):
    # 在庫切れでも値段が付いている品。記録だけ見ると「いまが最安値」になる
    ph = _history(tmp_path, (30, 1900), (15, 1700), (0, 1500))
    price_chart.set_out_of_stock(ph, "2026-12-27", date(2026, 12, 27))
    c = ph["chart"]
    assert c["headline"] == "いまは在庫切れです。最後の値段は 1,500 円でした" and "now" not in _kinds(c)
    assert c["tiles"][0]["value"] == "在庫切れ" and c["tiles"][0]["when"] == "12/27 確認"


def test_flat_price_and_just_out_of_stock(tmp_path):
    # 最後の値段のすぐ後に在庫切れになると、線の幅に在庫切れの帯が残らず 1 文の形になる
    ph = _history(tmp_path, (100, 3000), (50, 3000), (0.01, 3000), (0, None))
    assert ph["out_of_stock_now"] and ph["chart"]["flat"]
    price_chart.set_out_of_stock(ph, "2026-12-27", date(2026, 12, 27))
    assert ph["chart"]["text"] == "いまは在庫切れです。最後の値段は 3,000 円でした（12/27 確認）"


def test_table_has_the_time_only_for_the_second_move_of_a_day(tmp_path):
    # グラフをなぞる表示は表の日付を読む。同じ日に 2 回動いた日は、2 行目に時刻を渡す
    rows = _history(tmp_path, (30, 1900), (15, 1700), (14.9, 1500), (0, 1500))["table_rows"]
    assert [("at" in r, r["price"]) for r in rows] == [(False, 1900), (False, 1700), (True, 1500), (False, 1500)]
    assert rows[2]["at"].startswith(rows[2]["date"] + "T")


def test_back_in_stock_at_the_same_price(tmp_path):
    # 在庫切れの後に同じ値段で戻った日。記録のレーンは書き足さないので、カードの観測から「いま」を読む
    with open(tmp_path / "B0X.jsonl", "w", encoding="utf-8") as f:
        for ago, price in ((30, 1900), (15, 1700), (5, 1700), (2, None)):
            f.write(json.dumps({"ts": (END - timedelta(days=ago)).isoformat(), "source": "amazon", "price": price,
                                "availability": None if price else "現在在庫切れです。"}) + "\n")
    amazon = {"price": 1700, "price_observed_at": END.isoformat(), "availability": "在庫あり。"}
    data = {"product": {"asin": "B0X", "prices": {"amazon": amazon}}}
    assert build_post._attach_price_history(data, tmp_path)
    ph = data["price_history"]
    assert not ph["out_of_stock_now"] and ph["chart"]["tiles"][0]["value"] == "1,700 円" and ph["chart"]["bands"]


def test_usual_line_only_inside_the_plot(tmp_path):
    c = _history(tmp_path, (30, 1500), (15, 1900), (0, 1700))["chart"]
    price_chart.add_usual(c, 1700)
    assert 0 < c["usual"]["top"] < 100 and c["usual"]["text"] == "ふだん 1,700 円"
    far = _history(tmp_path, (30, 1500), (15, 1900), (0, 1700))["chart"]
    price_chart.add_usual(far, 9000)
    price_chart.add_usual(far, None)
    price_chart.add_usual(None, 1700)
    assert "usual" not in far


def test_month_ticks_and_year(tmp_path):
    c = _history(tmp_path, (170, 1500), (100, 1600), (50, 1550), (0, 1700))["chart"]
    assert 4 <= len(c["x"]) <= 7 and all(t["text"].endswith("月") for t in c["x"])
    assert price_chart.md("2025-01-05", date(2026, 12, 27)) == "2025/1/5"
    assert price_chart.md("2026-12-05", date(2026, 12, 27)) == "12/5"
