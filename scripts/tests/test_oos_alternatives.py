"""Amazon で品切れのページの「在庫のある近い商品」(案 1・2026-11-29)。

固定すること:
  - Amazon で今品切れのページだけに出す。在庫の文言を先に見る (価格が残っていても品切れの
    文言なら品切れ、予約・在庫ありの文言なら品切れではない)。取り扱い終了には出さない
  - 候補は意味の近傍 (semantic_related.json。向きを問わない) のうち、日次の観測で今 Amazon で
    買える (価格あり・在庫あり/残りわずか・新しい) 記事。年齢・種類の条件は関連のおすすめと同じ
  - 近い順に最大 4 件。🆚・🔁 に出したものは除き、1 件も無ければ節ごと出さない
  - テンプレートは価格の節の後に、空行を置いた見出しで出し、カードに data-nav-slot="oos-alt"
"""
from __future__ import annotations

import datetime
import json
import pathlib
import sys
import tempfile
import unittest

THIS_DIR = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(THIS_DIR.parent))
sys.path.insert(0, str(THIS_DIR))

import build_post as bp  # noqa: E402
from test_related_recommend import _entry  # noqa: E402

SELF = "B00SELF0000"


def _oos_data(*, availability="現在在庫切れです。", latest=5000, oos_now=True, price=0, discontinued=False):
    amazon = {"price": price, "availability": availability}
    if discontinued:
        amazon["discontinued"] = True
    data = {
        "product": {"asin": SELF, "name": "自分", "target_age": "3歳〜", "prices": {"amazon": amazon}},
        "tags": ["パズル"],
        "competitive_analysis": [],
    }
    if latest is not None:
        data["price_history"] = {"latest_price": latest, "out_of_stock_now": oos_now}
    return data


def _index(*entries):
    idx = {SELF: _entry(SELF, price=0)}
    for e in entries:
        idx[e["slug"].rsplit("-", 1)[-1]] = e
    return idx


class OutOfStockDetectTest(unittest.TestCase):
    def test_detects(self):
        self.assertTrue(bp._amazon_out_of_stock_now(_oos_data()))
        self.assertTrue(bp._amazon_out_of_stock_now(_oos_data(latest=None)))
        # 文言が無くても、価格が無く価格の記録の末尾が在庫切れの区間なら品切れ
        self.assertTrue(bp._amazon_out_of_stock_now(_oos_data(availability="")))

    def test_wording_wins_over_price(self):
        self.assertTrue(bp._amazon_out_of_stock_now(
            _oos_data(price=4800, availability="一時的に在庫切れ; 入荷時期は未定です。", oos_now=False)))
        self.assertTrue(bp._amazon_out_of_stock_now(
            _oos_data(availability="この商品は現在お取り扱いできません。", latest=None)))
        self.assertFalse(bp._amazon_out_of_stock_now(_oos_data(availability="この商品の発売予定日は2026年12月19日です。")))
        self.assertFalse(bp._amazon_out_of_stock_now(_oos_data(availability="残り2点 ご注文はお早めに")))

    def test_daily_state_wins_over_stale_card_wording(self):
        # 日次の観測が品切れなら、価格カードに古い「在庫あり。」が残っていても品切れ
        stale = _oos_data(price=4800, availability="在庫あり。", oos_now=False)
        self.assertFalse(bp._amazon_out_of_stock_now(stale))
        self.assertTrue(bp._amazon_out_of_stock_now(stale, "out_of_stock"))
        # 日次の観測が在庫ありなら、カードの文言が品切れでも品切れにしない
        self.assertFalse(bp._amazon_out_of_stock_now(_oos_data(), "in_stock"))
        # 日次の観測が不明なら、カードの文言で決める
        self.assertTrue(bp._amazon_out_of_stock_now(_oos_data(), "unknown"))
        self.assertFalse(bp._amazon_out_of_stock_now(_oos_data(discontinued=True), "out_of_stock"))

    def test_not_oos(self):
        self.assertFalse(bp._amazon_out_of_stock_now(_oos_data(price=4800, availability="在庫あり。")))
        self.assertFalse(bp._amazon_out_of_stock_now(_oos_data(discontinued=True)))
        self.assertFalse(bp._amazon_out_of_stock_now(_oos_data(availability="", oos_now=False)))
        self.assertFalse(bp._amazon_out_of_stock_now({"product": {}}))


class WatchBuyableTest(unittest.TestCase):
    def test_only_priced_fresh_in_stock(self):
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        old = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=30)).isoformat()
        items = {
            "B00INSTOCK1": {"p": 3000, "avail": "在庫あり。", "ts": now},
            "B00LOWSTOCK": {"p": 2000, "avail": "残り1点 ご注文はお早めに", "ts": now},
            "B00SOLDOUT1": {"p": None, "avail": "現在在庫切れです。", "ts": now},
            "B00PRICEOOS": {"p": 2500, "avail": "一時的に在庫切れ; 入荷時期は未定です。", "ts": now},
            "B00PREORDER": {"p": 5000, "avail": "この商品の発売予定日は2027年1月1日です。", "ts": now},
            "B00STALE001": {"p": 3000, "avail": "在庫あり。", "ts": old},
        }
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / "latest.json"
            p.write_text(json.dumps({"items": items}, ensure_ascii=False), encoding="utf-8")
            buyable, states = bp._load_watch_stock(p)
        self.assertEqual(buyable, {"B00INSTOCK1": 3000, "B00LOWSTOCK": 2000})
        # 在庫の状態は価格の無い観測も含む (古いものは除く)
        self.assertEqual(states["B00SOLDOUT1"], "out_of_stock")
        self.assertEqual(states["B00PREORDER"], "preorder")
        self.assertNotIn("B00STALE001", states)

    def test_missing_file(self):
        self.assertEqual(bp._load_watch_stock(pathlib.Path("does-not-exist.json")), ({}, {}))


class SemanticNeighborsTest(unittest.TestCase):
    def test_symmetric_and_max_score(self):
        raw = {
            "_meta": {"model": "x"},
            "b00aaaaaaa1": [{"asin": "b00bbbbbbb1", "score": 0.9}, {"asin": "b00ccccccc1", "score": 0.7}],
            "b00ccccccc1": [{"asin": "b00aaaaaaa1", "score": 0.8}, {"asin": "bad"}],
        }
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / "semantic_related.json"
            p.write_text(json.dumps(raw), encoding="utf-8")
            got = bp._load_semantic_neighbors(p)
        self.assertEqual(got["B00AAAAAAA1"], {"B00BBBBBBB1": 0.9, "B00CCCCCCC1": 0.8})
        self.assertEqual(got["B00BBBBBBB1"], {"B00AAAAAAA1": 0.9})  # 逆向きも入る
        self.assertEqual(got["B00CCCCCCC1"], {"B00AAAAAAA1": 0.8})

    def test_missing_file(self):
        self.assertEqual(bp._load_semantic_neighbors(pathlib.Path("does-not-exist.json")), {})


class RecommendTest(unittest.TestCase):
    def _run(self, data, idx, near, buyable=None):
        if buyable is None:
            buyable = {a: e["amazon_price"] for a, e in idx.items() if e["amazon_price"]}
        bp._recommend_in_stock_alternatives(data, idx, "", buyable, {SELF: near})
        return [c["asin"] for c in data["oos_alternatives"]]

    def test_nearest_first_and_filters(self):
        idx = _index(
            _entry("B00NEAR0001"), _entry("B00NEAR0002"), _entry("B00NEAR0003"),
            _entry("B00SOLDOUT1", price=0),
            _entry("B00OLDER001", age=120),
            _entry("B00ACTION01", types=("action",)),
            _entry("B00SHOWN001"), _entry("B00ALT00001"),
            _entry("B00NOTNEAR1"),                     # 近傍に無い
        )
        near = {"B00NEAR0001": 0.80, "B00NEAR0002": 0.95, "B00NEAR0003": 0.85, "B00SOLDOUT1": 0.99,
                "B00OLDER001": 0.99, "B00ACTION01": 0.99, "B00SHOWN001": 0.99, "B00ALT00001": 0.99,
                "B00NOARTICLE": 0.99}                  # 記事が無い
        data = _oos_data()
        data["competitive_analysis"] = [{"asin": "B00SHOWN001"}]
        data["alternatives"] = [{"asin": "B00ALT00001"}]
        data["same_price_band"] = {"cards": [{"asin": "B00NEAR0003"}]}
        self.assertEqual(self._run(data, idx, near), ["B00NEAR0002", "B00NEAR0001"])

    def test_uses_daily_state_of_self(self):
        idx = _index(_entry("B00OK000001"))
        stale = _oos_data(price=4800, availability="在庫あり。", oos_now=False)
        bp._recommend_in_stock_alternatives(stale, idx, "", {"B00OK000001": 3000},
                                            {SELF: {"B00OK000001": 0.9}}, {SELF: "out_of_stock"})
        self.assertEqual([c["asin"] for c in stale["oos_alternatives"]], ["B00OK000001"])

    def test_candidate_must_be_buyable_now_and_card_uses_observed_price(self):
        idx = _index(_entry("B00OK000001"), _entry("B00STALEP01"))
        data = _oos_data()
        bp._recommend_in_stock_alternatives(data, idx, "/base", {"B00OK000001": 4100},
                                            {SELF: {"B00OK000001": 0.9, "B00STALEP01": 0.95}})
        self.assertEqual(data["oos_alternatives"], [{
            "asin": "B00OK000001", "name": "商品 B00OK000001", "image": "",
            "internal_url": "/base/products/b00ok000001/", "internal_ivs_score_100": 70, "price": 4100}])

    def test_limit_four(self):
        idx = _index(*[_entry(f"B00CAND000{i}") for i in range(6)])
        near = {f"B00CAND000{i}": 0.9 - i / 100 for i in range(6)}
        self.assertEqual(self._run(_oos_data(), idx, near), [f"B00CAND000{i}" for i in range(4)])

    def test_nothing_when_not_oos_or_no_data(self):
        idx = _index(_entry("B00OK000001"))
        near = {"B00OK000001": 0.9}
        self.assertEqual(self._run(_oos_data(price=4800, availability="在庫あり。"), idx, near), [])
        self.assertEqual(self._run(_oos_data(discontinued=True), idx, near), [])
        self.assertEqual(self._run(_oos_data(), idx, near, buyable={}), [])
        data = _oos_data()
        bp._recommend_in_stock_alternatives(data, idx, "", {"B00OK000001": 1}, {})  # 近傍のデータが無い
        self.assertEqual(data["oos_alternatives"], [])


class TemplateTest(unittest.TestCase):
    def test_rendered_after_price_section_with_nav_slot(self):
        from test_build_post_buy_offer import AMZ, _data, _prices, _render
        d = _data(_prices(AMZ, None, None))
        d["oos_alternatives"] = [
            {"asin": "B00CAND0001", "name": "近い商品1", "image": "", "internal_url": "/products/b00cand0001/",
             "internal_ivs_score_100": 80, "price": 4980},
            {"asin": "B00CAND0002", "name": "近い商品2", "image": "", "internal_url": "/products/b00cand0002/",
             "internal_ivs_score_100": None, "price": 3000},
        ]
        md = _render(d)
        self.assertIn("Amazon で品切れのあいだに選べる近い商品", md)
        self.assertEqual(md.count('data-nav-slot="oos-alt"'), 2)
        self.assertIn("／￥4,980", md)
        self.assertIn('<span class="same-price-card-price">￥3,000', md)  # 点数が無いカードは価格だけ
        self.assertNotIn("None", md.split("品切れのあいだに")[1].split("</section>")[0])
        self.assertLess(md.index('id="price-compare"'), md.index("品切れのあいだに"))
        # 直前の HTML ブロックに飲まれないよう、見出しの前は空行
        self.assertRegex(md, r"\n\n### 🛒 Amazon で品切れのあいだに")

    def test_not_rendered_without_cards(self):
        from test_build_post_buy_offer import AMZ, _data, _prices, _render
        md = _render(_data(_prices(AMZ, None, None)))
        self.assertNotIn("品切れのあいだに", md)
        self.assertNotIn("oos-alt", md)


if __name__ == "__main__":
    unittest.main()
