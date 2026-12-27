"""買う先の決まり (buy_offer_rules) が、価格欄 (build_post._resolve_buy_offer) と同じ答えを返す。"""
from __future__ import annotations

import pathlib
import sys
import unittest

THIS_DIR = pathlib.Path(__file__).resolve().parent
SCRIPTS_DIR = THIS_DIR.parent
sys.path.insert(0, str(SCRIPTS_DIR))

import build_post  # noqa: E402
import buy_offer_rules  # noqa: E402

_ASIN = "B0TESTSCR1"
AMZ = {"price": 3000, "url": f"https://www.amazon.co.jp/dp/{_ASIN}/", "availability": "在庫あり。"}
RKT = {"price": 2800, "url": "https://item.rakuten.co.jp/shop/x/", "verified": True, "is_search": False}
YHO = {"price": 2900, "url": "https://store.shopping.yahoo.co.jp/shop/x.html", "verified": True,
       "is_search": False}
NONE = {"price": 0, "url": ""}
OOS_YHO = dict(YHO, price=1000, availability="outofstock")


def _prices(amazon=AMZ, rakuten=NONE, yahoo=NONE) -> dict:
    return {"amazon": amazon, "rakuten": rakuten, "yahoo": yahoo}


class BuyOfferRulesTest(unittest.TestCase):
    def test_matches_resolve_buy_offer(self):
        cases = [_prices(AMZ, RKT, YHO), _prices(AMZ, RKT, OOS_YHO),
                 _prices(AMZ, dict(RKT, verified=False), NONE), _prices(NONE, NONE, NONE)]
        for prices in cases:
            with self.subTest(prices=prices):
                offer = build_post._resolve_buy_offer({"product": {"prices": prices}})
                self.assertEqual(len(buy_offer_rules.priced_site_keys(prices)),
                                 offer["price_site_count"])
                found = buy_offer_rules.cheapest_purchasable(prices)
                primary = offer["primary"]
                if primary and primary["kind"] == "cheapest":
                    self.assertEqual(found, (primary["price"], primary["site"]))
                else:
                    self.assertIsNone(found)

    def test_amazon_stock_state_reexported(self):
        self.assertIs(build_post.amazon_stock_state, buy_offer_rules.amazon_stock_state)


if __name__ == "__main__":
    unittest.main()
