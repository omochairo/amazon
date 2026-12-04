"""記事ページの点数を特集・/price/・ブランドのページへ渡す page_scores (2026-12-04)。

build_post.py が記事ページの front matter と同じ値を書き、build_feature_lists /
build_category_hubs / build_price_dashboard / build_brand_hub_stats がそれを読む。
"""
import json
import os
import pathlib
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import page_scores  # noqa: E402
from score_calculator import ScoreResult  # noqa: E402


BD = {"brand_tier": 20, "safety_cert": 8, "age_fit": 10, "edu_value": 9,
      "media_exposure": 5, "multi_market": 10, "price_value": 12}


def _e(total, ivs=None):
    d = {"total_100": total, "breakdown": dict(BD)}
    if ivs is not None:
        d["ivs_score"] = ivs
    return d


def _boom():
    raise AssertionError("fallback should not be called")


class PageScoresTests(unittest.TestCase):
    def test_entry_from_meta(self):
        e = page_scores.entry_from_meta({"ivs_score_100": 72, "ivs_score": 3.6,
                                         "score_breakdown": {"brand_tier": 20}})
        self.assertEqual(e, {"total_100": 72, "ivs_score": 3.6, "breakdown": {"brand_tier": 20}})
        self.assertIsNone(page_scores.entry_from_meta({}))
        self.assertIsNone(page_scores.entry_from_meta({"ivs_score_100": True}))

    def test_write_load_roundtrip_and_lookup(self):
        with tempfile.TemporaryDirectory() as td:
            p = pathlib.Path(td) / "data" / "page_scores.json"
            page_scores.write({"B0AAAAAAA1": _e(81, 4.05)}, p)
            m = page_scores.load(p)
        sr = page_scores.score_for(m, "b0aaaaaaa1", _boom)
        self.assertEqual((sr.total_100, sr.ivs_score, sr.breakdown), (81, 4.05, BD))

    def test_fallback_when_missing(self):
        fb = ScoreResult(total_100=50, ivs_score=2.5, breakdown={})
        self.assertIs(page_scores.score_for({}, "B0AAAAAAA1", lambda: fb), fb)
        self.assertIs(page_scores.score_for({"B0OTHER0001": _e(1)}, "B0AAAAAAA1", lambda: fb), fb)
        # 内訳が欠けた値は使わない (compute_ivs_axes が落ちるため)
        partial = {"B0AAAAAAA1": {"total_100": 70, "breakdown": {"price_value": 15}}}
        self.assertIs(page_scores.score_for(partial, "B0AAAAAAA1", lambda: fb), fb)

    def test_load_missing_or_broken_is_empty(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(page_scores.load(pathlib.Path(td) / "nope.json"), {})
            bad = pathlib.Path(td) / "bad.json"
            bad.write_text("{", encoding="utf-8")
            self.assertEqual(page_scores.load(bad), {})

    def test_non_numeric_values_fall_back(self):
        fb = ScoreResult(total_100=50, ivs_score=2.5, breakdown={})
        bd_none = dict(BD, price_value=None)
        for bad in ({"total_100": True, "breakdown": dict(BD)},
                    {"total_100": 70, "breakdown": bd_none},
                    {"total_100": 70, "breakdown": dict(BD, age_fit="10")}):
            self.assertIs(page_scores.score_for({"B0AAAAAAA1": bad}, "B0AAAAAAA1", lambda: fb), fb)

    def test_production_build_only_for_default_dirs(self):
        root = page_scores.REPO_ROOT
        self.assertTrue(page_scores.is_production_build(root / "data" / "articles",
                                                        root / "hugo" / "content" / "posts"))
        with tempfile.TemporaryDirectory() as td:
            self.assertFalse(page_scores.is_production_build(root / "data" / "articles", td))
            self.assertFalse(page_scores.is_production_build(td, root / "hugo" / "content" / "posts"))

    def test_load_for_ignores_other_dirs(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(page_scores.load_for(td), {})

    def test_ivs_score_derived_like_calculator(self):
        sr = page_scores.score_for({"B0AAAAAAA1": _e(73)}, "B0AAAAAAA1", _boom)
        self.assertEqual(sr.ivs_score, round(73 / 20.0, 2))


def _article(asin, brand="レゴ", price=2000):
    return {"slug": f"2026-05-30-{asin}", "title": "t",
            "product": {"asin": asin, "name": asin, "brand": brand, "best_price": price,
                        "prices": {"amazon": {"price": price, "url": f"https://www.amazon.co.jp/dp/{asin}/"}}}}


class ReadersUsePageScoresTests(unittest.TestCase):
    def test_feature_lists_uses_page_score(self):
        import build_feature_lists as bfl
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            (root / "a.json").write_text(json.dumps(_article("B0FEATURE01")), encoding="utf-8")
            recs = bfl.load_articles(root, page_score_map={
                "B0FEATURE01": _e(37, 1.85)})
            plain = bfl.load_articles(root, page_score_map={})
        self.assertEqual(recs[0].ivs_100, 37)
        self.assertNotEqual(plain[0].ivs_100, 37)

    def test_price_dashboard_uses_page_score(self):
        import build_price_dashboard as bpd
        with tempfile.TemporaryDirectory() as td:
            p = pathlib.Path(td) / "a.json"
            p.write_text(json.dumps(_article("B0DASHBRD01")), encoding="utf-8")
            items = [{"asin": "B0DASHBRD01"}]
            bpd.enrich_items(items, {"B0DASHBRD01": {"path": str(p)}},
                             page_score_map={"B0DASHBRD01": _e(41)})
        self.assertEqual(items[0]["ivs_100"], 41)

    def test_brand_hub_uses_page_score(self):
        import build_brand_hub_stats as bhs
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            # 平均点は NARRATIVE_MIN_COUNT (3) 件以上のブランドだけに出る
            for a in ("B0BRANDHB01", "B0BRANDHB02", "B0BRANDHB03"):
                (root / f"{a}.json").write_text(json.dumps(_article(a)), encoding="utf-8")
            out = bhs.aggregate(root, page_score_map={
                "B0BRANDHB01": _e(40), "B0BRANDHB02": _e(60), "B0BRANDHB03": _e(50)})
        avgs = [b.get("avg_ivs_100") for b in out["brands"].values()]
        self.assertIn(50.0, avgs)


if __name__ == "__main__":
    unittest.main()
