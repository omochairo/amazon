"""楽天・Yahoo の中古等の出品を新品の価格として出さない (market_prices.is_unusable)。

実例 (2026-12-04): 楽天の照合結果に「【中古】プラントイ ダンシングアリゲーター」
7,327 円などが残り、商品ページの楽天の価格になっていた。refresh_shop_prices.py は
同じ出品を確かめ直すだけなので、一度中古を拾うと入れ替わらなかった。
"""
from __future__ import annotations

import pathlib
import sys
import unittest

THIS_DIR = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(THIS_DIR.parent))

import build_post  # noqa: E402
import fetch_cross_search as fcs  # noqa: E402
import market_prices  # noqa: E402

ASIN = "B000I8SMZE"
USED = {
    "title": "【中古】プラントイPLANTOYS 5105 ダンシングアリゲーター",
    "price": 7327,
    "url": "https://item.rakuten.co.jp/shop/10135253/",
    "availability": "instock",
    "matched_asin": ASIN,
    "search_keyword": "プラントイPLANTOYS 5105 ダンシングアリゲーター",
}


def article(rakuten_price: int = 7327) -> dict:
    return {"product": {
        "asin": ASIN,
        "name": "プラントイ ダンシングアリゲーター",
        "prices": {
            "amazon": {"price": 4280, "url": "https://www.amazon.co.jp/dp/B000I8SMZE/"},
            # 記事 JSON には同じ中古の出品が写されていることが多い
            "rakuten": {"price": rakuten_price, "url": USED["url"]},
        },
        "best_price": rakuten_price,
        "best_platform": "rakuten",
    }}


class UsedShopListingTest(unittest.TestCase):
    def test_product_page_uses_search_link_not_used_price(self):
        data = article()
        build_post._attach_market_prices(data, {ASIN: dict(USED)}, {})
        rakuten = data["product"]["prices"]["rakuten"]
        self.assertEqual(rakuten["price"], 0)
        self.assertTrue(rakuten["is_search"])
        self.assertEqual(data["product"]["best_platform"], "Amazon")
        self.assertEqual(data["product"]["best_price"], 4280)

    def test_resolve_price_does_not_fall_back_to_article_price(self):
        self.assertEqual(market_prices.resolve_price(7327, dict(USED), 4280, ""), 0)

    def test_quality_gate_rejects_used_listing(self):
        self.assertFalse(market_prices.matched_passes_quality(dict(USED), 4280))

    def test_used_match_is_searched_again(self):
        self.assertFalse(fcs._has_live_match({ASIN: dict(USED)}, ASIN))
        new = dict(USED, title="プラントイPLANTOYS 5105 ダンシングアリゲーター")
        self.assertTrue(fcs._has_live_match({ASIN: new}, ASIN))

    def test_fetch_and_build_share_one_pattern(self):
        self.assertIs(fcs._USED_LISTING_RE, market_prices.USED_LISTING_RE)


if __name__ == "__main__":
    unittest.main()
