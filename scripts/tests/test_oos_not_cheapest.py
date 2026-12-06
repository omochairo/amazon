"""在庫切れの価格を「最安」と強調しない・在庫切れのカードに売り場のバッジを出さない。

実例 (2026-12-06): B004KUEHDW は Amazon が「現在在庫切れです。」なのに、価格カードが
「最安」(is-cheapest) で「20pt 還元」「送料無料」まで付き、在庫のある楽天 ¥2,440 より
目立っていた。
"""
from __future__ import annotations

import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

import build_post  # noqa: E402
import price_overlay as po  # noqa: E402

OOS = "現在在庫切れです。"


def product(amazon_avail: str, rakuten_avail: str = "instock") -> dict:
    return {"prices": {
        "amazon": {"price": 2000, "availability": amazon_avail},
        "rakuten": {"price": 2440, "availability": rakuten_avail},
        "yahoo": {"price": 0, "is_search": True},
    }}


class BestPriceTest(unittest.TestCase):
    def test_out_of_stock_amazon_is_not_cheapest_when_rakuten_in_stock(self):
        p = product(OOS)
        build_post._recompute_best_price(p)
        self.assertEqual((p["best_price"], p["best_platform"]), (2440, "楽天市場"))
        self.assertTrue(p["best_in_stock"])

    def test_in_stock_amazon_stays_cheapest(self):
        p = product("在庫あり。")
        build_post._recompute_best_price(p)
        self.assertEqual((p["best_price"], p["best_platform"]), (2000, "Amazon"))

    def test_all_out_of_stock_falls_back_to_cheapest_overall(self):
        p = product(OOS, rakuten_avail="outofstock")
        build_post._recompute_best_price(p)
        self.assertEqual((p["best_price"], p["best_platform"]), (2000, "Amazon"))
        self.assertFalse(p["best_in_stock"])


class StockVocabularyTest(unittest.TestCase):
    def test_unavailable_wording_is_out_of_stock(self):
        from buy_offer_rules import amazon_stock_state
        # 2026-12-06 の latest.json に 20 件。stock_status (#5483) は既に在庫切れに分類していた
        self.assertEqual(amazon_stock_state("この商品は現在お取り扱いできません。"), "outofstock")
        self.assertEqual(amazon_stock_state("入荷未定"), "outofstock")
        self.assertEqual(amazon_stock_state("在庫あり。"), "instock")

    def test_unavailable_wording_is_not_cheapest(self):
        p = product("この商品は現在お取り扱いできません。")
        build_post._recompute_best_price(p)
        self.assertEqual(p["best_platform"], "楽天市場")


class FeatureListBestPriceTest(unittest.TestCase):
    def test_hub_prefers_in_stock_site(self):
        import build_feature_lists as bfl
        rec = bfl.ArticleRecord.__new__(bfl.ArticleRecord)
        rec.price_amazon, rec.price_rakuten, rec.price_yahoo = 2000, 2440, None
        rec.availability = OOS
        rec.best_price, rec.best_platform = 2000, "Amazon"
        bfl._recompute_best_price(rec)
        self.assertEqual((rec.best_price, rec.best_platform), (2440, "楽天市場"))
        rec.availability = "在庫あり。"
        bfl._recompute_best_price(rec)
        self.assertEqual((rec.best_price, rec.best_platform), (2000, "Amazon"))


class OutOfStockBadgesTest(unittest.TestCase):
    def test_out_of_stock_observation_clears_offer_badges(self):
        obs = po.PriceObservation(asin="B004KUEHDW", price=2000, savings_percentage=0,
                                  availability=OOS, observed_at="2026-12-06T01:56:11+00:00",
                                  source="price_watch")
        amazon = {"price": 2000, "loyalty_points": 20, "free_shipping": True,
                  "savings_percentage": 27}
        po.apply_to_amazon_entry(amazon, obs)
        self.assertEqual(amazon["loyalty_points"], 0)
        self.assertFalse(amazon["free_shipping"])
        self.assertEqual(amazon["savings_percentage"], 0)

    def test_in_stock_observation_keeps_badges(self):
        obs = po.PriceObservation(asin="B0000683A4", price=13675, savings_percentage=0,
                                  availability="在庫あり。", observed_at="2026-12-06T01:55:52+00:00",
                                  source="price_watch")
        amazon = {"price": 13000, "loyalty_points": 137, "free_shipping": True}
        po.apply_to_amazon_entry(amazon, obs)
        self.assertEqual(amazon["loyalty_points"], 137)
        self.assertTrue(amazon["free_shipping"])


if __name__ == "__main__":
    unittest.main()
