"""genre_hub_candidates (navi-brain#211 L2 のジャンル候補の数え上げ)。"""
from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import genre_hub_candidates as g  # noqa: E402


@dataclass
class Rec:
    asin: str
    ivs_score: float | None
    ivs_100: int | None = None
    best_price: int | None = 1000


def _recs(prefix: str, n: int, ivs: float):
    return [Rec(f"{prefix}{i:03d}", ivs, int(ivs * 20)) for i in range(n)]


def test_is_selection_query():
    assert g.is_selection_query("三輪車 おすすめ")
    assert g.is_selection_query("三輪車2歳")
    assert g.is_selection_query("パズル 3才")
    assert g.is_selection_query("ボードゲーム 何歳から")
    assert not g.is_selection_query("三輪車 どこで売ってる")


def test_genre_vocabulary_reads_both_files_and_drops_generic(tmp_path):
    tt = tmp_path / "tt.yaml"
    tt.write_text("types:\n  - key: a\n    keywords: [パズル, おもちゃ, ジグソー, x]\n", encoding="utf-8")
    cp = tmp_path / "cp.yaml"
    cp.write_text('clusters:\n  - key: c\n    match: "トランポリン|(?i)lego|パズル"\n', encoding="utf-8")
    v = g.genre_vocabulary(tt, cp)
    # 重複・広すぎる語・1 文字・正規表現の断片は落とす
    assert v == ["パズル", "ジグソー", "トランポリン"]


def test_genre_vocabulary_missing_files(tmp_path):
    assert g.genre_vocabulary(tmp_path / "no.yaml", tmp_path / "no2.yaml") == []


def test_demand_queries_merges_sources_and_strips_spaces(tmp_path):
    d = tmp_path / "d.json"
    d.write_text(json.dumps({"keywords": [{"keyword": "パズル", "source_queries": ["パズル おすすめ"]}]},
                            ensure_ascii=False), encoding="utf-8")
    u = tmp_path / "u.json"
    u.write_text(json.dumps({"keywords": [{"query": "三輪車2歳"}]}, ensure_ascii=False), encoding="utf-8")
    q = tmp_path / "q.jsonl"
    q.write_text('{"query": "ＬＥＧＯ 人気"}\nnot json\n', encoding="utf-8")
    assert g.demand_queries(d, u, q) == {"パズル", "パズルおすすめ", "三輪車2歳", "lego人気"}


def test_demand_terms_counts_selection_queries_and_skips_character_brand():
    queries = {"パズルおすすめ", "パズル3歳", "パズルどこで売ってる", "トミカ人気", "レゴおすすめ", "積み木"}
    terms = g.demand_terms(
        ["パズル", "トミカ", "レゴ", "積み木"], queries,
        is_character=lambda w: w == "トミカ", is_brand=lambda w: w == "レゴ")
    # 積み木は選ぶ系の検索が無い
    assert terms == [("パズル", 2)]


def test_evaluate_thresholds_and_overlap():
    puzzle = _recs("P", 20, 4.0)
    few = _recs("F", 10, 4.0)
    low = _recs("L", 20, 3.0)
    music = _recs("M", 20, 4.0)
    records = puzzle + few + low + music
    text = {r.asin: "パズル" for r in puzzle}
    text.update({r.asin: "けん玉" for r in few})
    text.update({r.asin: "クレヨン" for r in low})
    text.update({r.asin: "ピアノ" for r in music})
    existing = {"theme:music": {r.asin for r in music}}
    out = {c.keyword: c for c in g.evaluate(
        [("パズル", 3), ("けん玉", 2), ("クレヨン", 1), ("ピアノ", 1)], records, text, existing)}
    assert out["パズル"].passed and out["パズル"].articles == 20 and len(out["パズル"].top) == 20
    assert out["けん玉"].reasons == ["articles<15"]
    assert out["クレヨン"].reasons == ["ivs3.8+<8"]
    assert not out["ピアノ"].passed and out["ピアノ"].overlap_with == "theme:music"


def test_evaluate_later_candidate_compared_with_passed_pool():
    # 先に通った「お絵かき」に、後の「クレヨン」の商品が全部入っている → 2 本作らない
    base = _recs("A", 30, 4.0)
    text = {r.asin: "お絵かき" for r in base}
    for r in base[:20]:
        text[r.asin] += " クレヨン"
    out = g.evaluate([("お絵かき", 2), ("クレヨン", 1)], base, text, {})
    assert out[0].passed
    assert not out[1].passed and out[1].overlap_with == "candidate:お絵かき"


def test_evaluate_failed_candidate_not_added_to_compare():
    few = _recs("A", 10, 4.0)
    text = {r.asin: "けん玉 こま" for r in few}
    more = _recs("B", 10, 4.0)
    text.update({r.asin: "こま" for r in more})
    out = g.evaluate([("けん玉", 2), ("こま", 1)], few + more, text, {})
    assert not out[0].passed
    assert out[1].passed and out[1].overlap == 0.0


def test_evaluate_top_sorted_by_score():
    recs = [Rec("A", 4.0, 80), Rec("B", 4.5, 90), Rec("C", 3.9, 78)]
    out = g.evaluate([("x", 1)], recs, {r.asin: "x" for r in recs}, {}, min_articles=1, min_eligible=1, top_n=2)
    assert out[0].top == ["B", "A"]


def test_overlap_ratio_empty():
    assert g.overlap_ratio([], {"A"}) == 0.0
