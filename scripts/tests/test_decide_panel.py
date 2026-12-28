"""記事の冒頭の箱の図 (navi-brain#293)。"""
from __future__ import annotations

import pathlib
import re
import sys
from datetime import datetime, timedelta, timezone

import pytest
import yaml
from jinja2 import Environment, FileSystemLoader

SCRIPTS = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import decide_panel as dp  # noqa: E402
import score_calculator as sc  # noqa: E402

NOW = datetime(2026, 12, 27, 3, tzinfo=timezone.utc)
TODAY = "2026-12-26"


def points(price=3000, days=60, step=5):
    return [(NOW - timedelta(days=d), price) for d in range(days, 0, -step)]


@pytest.mark.parametrize("price,zone", [(2000, "low"), (3000, "usual"), (2990, "usual"), (4000, "high")])
def test_price_gauge_zones(price, zone):
    g = dp.price_gauge(points(), price, TODAY, NOW)
    assert g["zone"] == zone and g["word"] == dp.ZONES[zone] and g["usual"] == 3000
    assert 0 < g["pos"] < 100 and (g["pos"] < 50) == (price < 3000)


def test_price_gauge_is_silent_when_it_cannot_tell():
    assert dp.price_gauge(points(days=20), 2000, TODAY, NOW) is None      # 観測が短い
    assert dp.price_gauge(points()[:2], 2000, TODAY, NOW) is None         # 観測が少ない
    assert dp.price_gauge(points(), 2000, "2026-12-01", NOW) is None      # 値段が古い
    assert dp.price_gauge(points(), 0, TODAY, NOW) is None
    assert dp.price_gauge(points(), 2000, None, NOW) is None


def test_same_words_as_the_price_page():
    """値下げ一覧 (/price/) に載る下がり方なら、記事でも「いつもより安い」になる。"""
    import build_price_dashboard as dash
    g = dp.price_gauge(points(), int(3000 - max(dash._DROP_YEN_THRESHOLD, 3000 * dash._DROP_PCT_THRESHOLD)), TODAY, NOW)
    assert g["zone"] == "low"


def bd(level=3, edu=2, **kw):
    return {"maker_level": level, "edu": edu, **{k: 0 for k in ("proven", "split", "vary", "step", "end", "part")}, **kw}


def result(b, **labels):
    t = sc.total(b)
    return sc.ScoreResult(total_100=t, ivs_score=t / 20, breakdown=b,
                          labels={"edu": ["ことば", "想像"][:b["edu"]], "unit": "本体", "kind": "toy", **labels})


def test_usual_needs_enough_verified_items():
    assert dp.usual_by_kind([("toy", bd())] * 19 + [("toy", bd(1))] * 50) == {}
    u = dp.usual_by_kind([("toy", bd(split=1))] * 20)["toy"]
    assert u["total"] == sc.total(bd(split=1)) and u["axes"] == sc.compute_ivs_axes(bd(split=1))


def test_reason_only_for_clearly_low_items():
    u = {"axes": sc.compute_ivs_axes(bd(split=1)), "total": sc.total(bd(split=1))}
    assert not dp.score_panel(result(bd()), u)["low_reason"]             # 1 段低いだけ
    assert dp.score_panel(result(bd(edu=0)), u)["low_reason"]
    assert dp.score_panel(result(bd(1)), None)["low_reason"]             # 上限が付く品は必ず


@pytest.mark.parametrize("texts,want", [
    (["電池不要"], ("いらない", "")), (["単3電池 3本(別売)"], ("単3 × 3", "別売り")),
    (["USB充電式"], ("充電式", "")), (["電池不要", "単3電池 2本使用"], None), (["木製"], None),
])
def test_battery_tile(texts, want):
    t = dp.battery_tile(texts)
    assert (t and (t["value"], t["sub"])) == want


def test_size_tile_prefers_the_toy_over_the_box():
    assert dp.size_tile(["本体サイズ：幅20×奥行10×高さ5cm", "パッケージサイズ：30×20×10cm"], {})["value"] == "約 20×10×5 cm"
    assert dp.size_tile(["本体サイズ：200×100×50mm"], {})["value"] == "約 20×10×5 cm"
    dims = {"dimensions": {"width": "20 cm", "depth": "10 cm", "height": "5 cm"}}
    assert dp.size_tile([], dims)["value"] == "約 20×10×5 cm"
    assert dp.size_tile(["梱包サイズ 20×10×5cm"], dims) is None


@pytest.mark.parametrize("s,want", [("2-4", (2, 4)), ("2人以上", (2, 0)), ("1", (1, 1)), ("何人でも", (2, 0)),
                                    ("最大6", (2, 6)), ("24", None), ("複数", None), (None, None)])
def test_people_range(s, want):
    assert dp.people_range(s) == want


BOOK = {"fun": [{"key": "mane", "icon": "🤗", "label": "まねっこ"}],
        "rows": [{"key": "age", "text": "0歳〜3歳"}, {"key": "length", "text": "24 ページ・約 40 秒"},
                 {"key": "loved", "text": "2005 年に刊行"}]}


def test_book_bands():
    b = {x["key"]: x for x in dp.book_bands(BOOK, NOW)}
    assert list(b) == ["age", "length", "fun", "loved"]
    assert b["age"]["text"] == "0〜3 歳" and b["length"]["text"] == "24 ページ・約 40 秒"
    assert b["fun"]["pos"] == 90 and b["loved"]["text"] == "2005 年から"
    assert dp.book_bands(None) == [] and dp.book_bands({"rows": [], "fun": []}) == []
    assert b["age"]["faces"] == ["👶", "🧒"] and b["length"]["mark"] == "😊"      # 目印は中身で変わる絵
    assert b["fun"]["mark"] == "🤗" and b["loved"]["mark"] == "🌿"
    assert set(dp._FUN_MARK) == set(dp._FUN_POS) == set(yaml.safe_load(
        (SCRIPTS.parent / "data" / "picture_book_guide.yaml").read_text(encoding="utf-8"))["fun_types"])


def test_age_alone_does_not_make_a_panel(tmp_path):
    art = {"product": {"asin": "B0TEST0001", "name": "積み木"}}
    p = dp.build(art, result(bd()), asin="B0TEST0001", age_months=36, usual={}, repo_root=tmp_path)
    assert p["fit"] == [] and p["axes"] and p["explain"]
    art["technical_specs"] = {"other": ["電池不要"]}
    p = dp.build(art, result(bd()), asin="B0TEST0001", age_months=36, usual={}, repo_root=tmp_path)
    assert [t["value"] for t in p["fit"]] == ["3 歳〜", "いらない"]


def test_templates_render_and_bar_adds_up():
    env = Environment(loader=FileSystemLoader(str(SCRIPTS / "templates")))
    m = env.get_template("decide_panel.j2").module
    r = result(bd(split=1, step=1))
    html = str(m.breakdown(sc.explain(r), r.total_100))
    widths = [int(x) for x in re.findall(r"flex-grow:(\d+)", html)]
    assert sum(widths) == 100 and sum(widths[:-1]) == r.total_100      # 帯の長さ = 点
    axes = str(m.axes(dp.score_panel(r, None)))
    assert all(label in axes for _, _, label in sc.AXES)
    g = dp.price_gauge(points(), 2000, TODAY, NOW)
    assert "いつもより安い" in str(m.gauge(g, ["楽天"], "")) and "2026-12-26 時点" in str(m.gauge(g, [], ""))
    assert "まねっこ" in str(m.book(dp.book_bands(BOOK, NOW)))


def test_maker_note_and_award_badge():
    """受賞は点でも軸でもなく、印で見せる (K 2026-12-28)。実績の厚い会社は 5、確かめられた会社は 4。"""
    m = Environment(loader=FileSystemLoader(str(SCRIPTS / "templates")), autoescape=False).get_template("decide_panel.j2").module
    for b, value, note in ((bd(proven=1), 5, "実績の厚いメーカー"), (bd(), 4, "メーカーを確認ずみ"),
                           (bd(2), 2, "会社は分かる"), (bd(1), 1, "会社を確かめられない")):
        row = dp.score_panel(result(b), None)["rows"][0]
        assert (row["key"], row["value"], row["note"]) == ("maker", value, note)
    panel, won = dp.score_panel(result(bd()), None), ["日本おもちゃ大賞2024 大賞", "グッド・トイ2021 受賞"]
    assert "受賞" not in str(m.axes(panel)) and "dp-awards" not in str(m.book(dp.book_bands(BOOK, NOW)))
    for html in (str(m.axes(panel, won)), str(m.book(dp.book_bands(BOOK, NOW), won))):
        assert html.count('class="dp-award"') == 2 and "日本おもちゃ大賞2024 大賞</p>" in html and "<details>" not in html
    many = str(m.axes(panel, [f"賞{i} 受賞" for i in range(7)]))
    assert "ほか 4 つの受賞" in many and many.count('class="dp-award"') == 7


@pytest.mark.parametrize("months, text", [(0, "0 か月〜"), (8, "8 か月〜"), (12, "1 歳〜"), (18, "18 か月〜"),
                                          (30, "2 歳半〜"), (39, "3 歳 3 か月〜"), (72, "6 歳〜")])
def test_age_tile_never_rounds_the_age_down(months, text):
    assert dp.age_tile(months)["value"] == text


def test_age_tile_says_estimate_when_no_maker_age():
    assert dp.age_tile(36)["name"] == "対象年齢" and dp.age_tile(36, True)["name"] == "年齢の目安"
