"""商品ページの「値段の動き」のグラフ (scripts/price_chart.py)。"""
from __future__ import annotations

import json
import pathlib
import re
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
    assert price_chart.card(ph) is None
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


def _views(chart):
    return {c["key"]: c for c in [*chart["short"], chart]}


def _xy(points):
    return [tuple(map(float, p.split(","))) for p in points.split()]


def test_ranges_and_first_view(tmp_path):
    moves = [(160, 1500), (100, 2500), (60, 1900), (20, 1700), (10, 1800), (0, 1800)]
    c = _history(tmp_path, *moves)["chart"]
    v = _views(c)
    assert list(v) == ["30", "90", "max"] and c["first"] == "90"
    # 短い期間の最安・最高は、その期間の中だけで数える。左端はその前から続いている値段
    assert [t["value"] for t in v["90"]["tiles"]] == ["1,800 円", "1,700 円", "2,500 円"]
    assert [t["value"] for t in v["30"]["tiles"]] == ["1,800 円", "1,700 円", "1,900 円"]
    assert v["90"]["headline"].startswith("この 3か月でいちばん安かった")
    # どの期間でも、線は図の左端から右端まで
    for one in v.values():
        x0, _, w, _ = map(float, one["view"].split())
        xs = [x for ln in one["lines"] for x, _ in _xy(ln["points"])]
        assert abs(min(xs) - x0) < 0.2 and abs(max(xs) - x0 - w) < 0.2
        assert all(0 <= m["left"] <= 100 and 0 <= m["top"] <= 100 for m in one["marks"])


def test_range_tab_only_when_it_differs_from_all(tmp_path):
    c = _history(tmp_path, (100, 1500), (20, 1700), (0, 1600))["chart"]       # 100 日は 3 か月とほぼ同じ
    assert list(_views(c)) == ["30", "max"] and c["first"] == "max"
    c = _history(tmp_path, (33, 1500), (20, 1700), (0, 1600))["chart"]
    assert c["short"] == [] and c["first"] == "max"


def test_first_view_is_all_when_three_months_did_not_move(tmp_path):
    c = _history(tmp_path, (160, 1500), (120, 1900), (60, 1900), (0, 1900))["chart"]
    v = _views(c)
    assert c["first"] == "max" and v["90"]["headline"] == "この 3か月、値段は 1,900 円のまま動いていません"
    assert _kinds(v["90"]) == ["now"]


def test_lowest_only_in_the_short_range_says_so(tmp_path):
    c = _history(tmp_path, (160, 1500), (100, 2500), (30, 1900), (0, 1800))["chart"]
    text = _views(c)["90"]["headline"]
    assert text.startswith("いまが、この 3か月でいちばん安い値段です。") and text.endswith("には 1,500 円でした") and "🏅" not in text


def test_out_of_stock_the_whole_month_has_no_tab(tmp_path):
    c = _history(tmp_path, (160, 1500), (120, 1900), (50, 1700), (45, None), (0, None))["chart"]
    assert "30" not in _views(c)


def test_out_of_stock_rewrites_every_range(tmp_path):
    ph = _history(tmp_path, (160, 1500), (60, 1900), (20, 1600), (0, 1700))
    price_chart.set_out_of_stock(ph, None)
    for one in _views(ph["chart"]).values():
        assert one["headline"].startswith("いまは在庫切れです") and "now" not in _kinds(one)


def test_crowded_line_is_grouped(tmp_path):
    # 毎日上下する値段。途中の 1 日だけ飛び抜けて高い
    moves = [(d, 9000 if d == 40 else 2000 + (d % 2) * 300) for d in range(160, -1, -1)]
    v = _views(_history(tmp_path, *moves)["chart"])
    assert v["90"]["grouped"] == 3 and v["max"]["grouped"] == 7
    for one in (v["90"], v["max"]):
        line = _xy(one["lines"][0]["points"])
        turns = sum(a[1] != b[1] for a, b in zip(line, line[1:]))
        assert turns <= 40                                  # 160 回の上下がそのまま並ばない
        assert [x for x, _ in line] == sorted(x for x, _ in line)
        # 1 日だけの高値は、線では目立たせず、帯と「最高」の印に残す
        band = [y for area in one["areas"] for _, y in _xy(area)]
        assert min(band) < min(y for _, y in line) and one["tiles"][2]["value"] == "9,000 円"


def test_grouped_line_ends_at_the_current_price(tmp_path):
    moves = [(d, 2000 + (d % 2) * 300) for d in range(160, 0, -1)] + [(0, 1500)]
    c = _views(_history(tmp_path, *moves)["chart"])["max"]
    bottom, top = c["range"]
    _, y0, _, h = map(float, c["view"].split())
    end = _xy(c["lines"][-1]["points"])[-1]
    assert abs((end[1] - y0) / h - (top - 1500) / (top - bottom)) < 0.02


def test_calm_line_is_not_grouped(tmp_path):
    c = _history(tmp_path, (160, 1500), (100, 2500), (60, 1900), (0, 1700))["chart"]
    assert not any(one["grouped"] for one in _views(c).values())


def _inside(one):
    """線と塗りが、図の枠からはみ出していないか。"""
    x0, y0, w, h = map(float, one["view"].split())
    return all(x0 <= x <= x0 + w and y0 <= y <= y0 + h
               for pts in [ln["points"] for ln in one["lines"]] + one["areas"] for x, y in _xy(pts))


def test_range_that_starts_out_of_stock(tmp_path):
    # 在庫切れのまま期間に入り、違う値段で戻った。期間より前の値段は、線にも最安値にも出さない
    c = _history(tmp_path, (160, 1200), (60, 1500), (45, None), (1, 1800), (0, 1800))["chart"]
    one = _views(c)["30"]
    assert _inside(one) and one["bands"][0]["left"] == 0
    assert one["headline"] == "この 1か月、買えた日の値段は 1,800 円のまま。在庫切れの日もありました"
    assert _inside(_views(c)["90"]) and _inside(c)


def test_line_and_marks_agree_in_a_narrow_range(tmp_path):
    # 記録ぜんぶでは大きく動き、直近は少しだけ動いた品。狭い値幅に引き伸ばしても、線と印は同じ高さ
    c = _history(tmp_path, (160, 90000), (50, 5000), (20, 5040), (0, 4980))["chart"]
    one = _views(c)["30"]
    _, y0, _, h = map(float, one["view"].split())
    now = next(m for m in one["marks"] if m["kind"] == "now")
    assert abs((_xy(one["lines"][-1]["points"])[-1][1] - y0) / h * 100 - now["top"]) < 1 and _inside(one)
    bottom, top = one["range"]      # 左端は、期間に入る前から続いている 5,000 円の高さ
    assert abs((_xy(one["lines"][0]["points"])[0][1] - y0) / h - (top - 5000) / (top - bottom)) < 0.01


def test_invisible_moves_do_not_make_it_crowded(tmp_path):
    # 毎日 10 円ずつ上下しても、1 万円の動きがある図では平らに見える。まとめ描きにはしない
    moves = [(160, 20000)] + [(d, 10000 + (d % 2) * 10) for d in range(120, -1, -1)]
    v = _views(_history(tmp_path, *moves)["chart"])
    assert not v["max"]["grouped"]


def test_group_keeps_a_spike_on_the_boundary():
    xy = [(52.0, 50.0), (100.0, 50.0), (100.0, 20.0), (100.0, 50.0), (296.0, 50.0)]
    line, band = price_chart._group(xy, 296.0, 14.0)
    assert {y for _, y in line} == {50.0} and min(y for _, y in band) == 20.0
    assert (line[0][0], line[-1][0]) == (52.0, 296.0)


# ---- 一覧のカードに出す小さい図 (price_chart.card) ----

def _card(tmp_path, *recs):
    return price_chart.card(_history(tmp_path, *recs))


def _ys(path):
    """path の中の y 座標 (M x y / V y / L x y)。"""
    out = []
    for cmd, args in re.findall(r"([MHVLZ])([\d ]*)", path):
        nums = [int(n) for n in args.split()]
        out += nums[1:] if cmd in "ML" else nums if cmd == "V" else []
    return out


def test_card_is_one_line_when_the_price_never_moved(tmp_path):
    ph = _history(tmp_path, (40, 1500), (15, 1500), (0, 1500))
    assert price_chart.card(ph) == {"flat": "この 40 日ずっと", "price": "¥1,500"}
    price_chart.set_out_of_stock(ph, None)
    assert price_chart.card(ph) is None                             # 買えない品に「ずっと同じ値段」と言わない


def test_card_is_none_without_enough_records(tmp_path):
    assert _card(tmp_path, (20, 1500), (10, 1500), (0, 1500)) is None
    assert price_chart.card(None) is None and price_chart.card({}) is None


def test_card_is_none_when_only_the_stock_changed(tmp_path):
    assert _card(tmp_path, (30, 1500), (20, None), (15, 1500), (0, 1500)) is None


def test_card_lists_prices_from_high_to_low(tmp_path):
    c = _card(tmp_path, (30, 1500), (15, 1900), (0, 1700))
    assert [(p["kind"], p["value"]) for p in c["prices"]] == [("high", "¥1,900"), ("now", "¥1,700"), ("low", "¥1,500")]
    assert c["chip"] is None and sorted(d["kind"] for d in c["dots"]) == ["high", "low", "now"]


def test_card_at_the_lowest_price(tmp_path):
    c = _card(tmp_path, (30, 1900), (15, 1700), (0, 1500))
    assert c["chip"] == {"kind": "low", "text": "🏅 いま最安"}
    assert [p["kind"] for p in c["prices"]] == ["high", "now"]      # 最安の行は「いま」と同じなので省く


def test_card_at_the_highest_price(tmp_path):
    c = _card(tmp_path, (30, 1500), (15, 1700), (0, 1900))
    assert c["chip"] is None and [p["kind"] for p in c["prices"]] == ["now", "low"]


def test_card_out_of_stock(tmp_path):
    c = _card(tmp_path, (30, 1500), (20, 1700), (15, 1900), (5, None), (0, None))
    assert c["chip"]["text"] == "在庫切れ" and c["oos"]
    assert [p["kind"] for p in c["prices"]] == ["high", "low"] and "now" not in [d["kind"] for d in c["dots"]]


def test_card_checked_out_of_stock_by_the_daily_lane(tmp_path):
    ph = _history(tmp_path, (30, 1900), (15, 1700), (0, 1500))
    price_chart.set_out_of_stock(ph, None)
    assert price_chart.card(ph)["chip"]["kind"] == "oos"            # 「いま最安」とは出さない


def test_card_shows_the_same_period_as_the_product_page(tmp_path):
    recs = [(200, 3000), (150, 2000)] + [(d, 2400 + d % 3 * 100) for d in range(60, -1, -4)]
    ph = _history(tmp_path, *recs)
    chart, card = ph["chart"], price_chart.card(ph)
    first = next(c for c in price_chart._every(chart) if c["key"] == chart["first"])
    assert (card["from"], card["to"]) == (price_chart.md(first["from"]), price_chart.md(first["to"]))


def test_card_line_stays_inside_the_box_and_the_area_closes(tmp_path):
    c = _card(tmp_path, (90, 1500), (60, 1500), (30, 1900), (15, 1200), (0, 1700))
    assert c["gap"] and c["line"]                                   # 記録の無い期間と、有る期間
    assert all(0 <= y <= 100 for y in _ys(c["line"] + c["gap"] + c["area"]))
    assert c["area"].endswith("Z") and "V100H" in c["area"]
    now = next(d for d in c["dots"] if d["kind"] == "now")
    assert abs(now["top"] - _ys(c["line"])[-1]) <= 1 and now["left"] == 100


def test_card_path_is_short_but_keeps_spikes():
    # 1000x400 → 300x100。同じ向きに続く点は 1 つに、行って戻る (1 日だけ安い) 動きは残す
    assert price_chart._card_path("0,0 100,0 500,0 500,200 1000,200") == "M0 0H150V50H300"
    assert price_chart._card_path("0,0 500,0 500,400 500,0 1000,0") == "M0 0H150V100V0H300"
    assert price_chart._card_path("0,0 1000,0", base=True) == "M0 0H300V100H0Z"


def test_cards_file_is_read_by_upper_case_asin(tmp_path):
    out = price_chart.write_cards({"B0X": {"line": "M0 0"}}, tmp_path / "data" / "price_sparks.json")
    assert json.loads(out.read_text(encoding="utf-8")) == {"sparks": {"B0X": {"line": "M0 0"}}}
