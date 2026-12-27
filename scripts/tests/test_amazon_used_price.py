"""中古の価格を新品の値下げと取り違えない (amazon_condition.py)。

実例: B07NVJLSVQ (ワンダフルドリームタッチパソコン) は 22,724 円が続いたあと
新品在庫が切れて中古の出品が Buy Box を取り、4,280 円を「72% OFF」として
/price/ の先頭と商品ページの最安値に出していた。
"""
from __future__ import annotations

import json
import pathlib
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

THIS_DIR = pathlib.Path(__file__).resolve().parent
SCRIPTS_DIR = THIS_DIR.parent
sys.path.insert(0, str(SCRIPTS_DIR))
sys.path.insert(0, str(THIS_DIR))

import amazon_condition  # noqa: E402
import build_price_dashboard  # noqa: E402
import fetch_amazon  # noqa: E402
import fetch_price_watch as F  # noqa: E402
import price_history  # noqa: E402
import price_overlay  # noqa: E402
import test_build_post_buy_offer as TB  # noqa: E402

ASIN = "B07NVJLSVQ"


def _listing(price, avail="残り1点 ご注文はお早めに", condition=None, savings=None):
    listing = {"price": {"money": {"amount": price}}, "availability": {"message": avail}}
    if savings is not None:
        listing["price"]["savings"] = {"percentage": savings}
    if condition is not None:
        listing["condition"] = {"value": condition, "subCondition": "VeryGood", "conditionNote": ""}
    return listing


def _item(*listings, asin=ASIN):
    return {"asin": asin, "offersV2": {"listings": list(listings)}}


class PickListingTest(unittest.TestCase):
    def test_used_only(self):
        listing, cond = amazon_condition.pick_listing(_item(_listing(4280, condition="Used")))
        self.assertEqual(cond, "used")
        self.assertEqual(listing["price"]["money"]["amount"], 4280)
        self.assertFalse(amazon_condition.is_new(cond))

    def test_new_preferred_over_used_buybox(self):
        item = _item(_listing(4280, condition="Used"), _listing(22724, condition="New"))
        listing, cond = amazon_condition.pick_listing(item)
        self.assertEqual(cond, "new")
        self.assertEqual(listing["price"]["money"]["amount"], 22724)

    def test_missing_or_unknown_condition_is_treated_as_new(self):
        for listing in (_listing(1980), _listing(1980, condition="Unknown")):
            with self.subTest(listing=listing):
                _, cond = amazon_condition.pick_listing(_item(listing))
                self.assertIsNone(cond)
                self.assertTrue(amazon_condition.is_new(cond))

    def test_no_listings(self):
        self.assertEqual(amazon_condition.pick_listing({"asin": ASIN}), (None, None))

    def test_unavailable_text_is_read_as_out_of_stock_everywhere(self):
        import stock_status
        from buy_offer_rules import amazon_stock_state
        text = amazon_condition.NEW_UNAVAILABLE_TEXT
        self.assertTrue(price_overlay.is_explicitly_unavailable(text))
        self.assertEqual(stock_status.classify_availability(text)[0], stock_status.STATE_OUT_OF_STOCK)
        self.assertEqual(amazon_stock_state(text), "outofstock")


class FetchPriceWatchTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self._tmp.name)
        self.articles = self.root / "articles"
        self.articles.mkdir()
        (self.articles / "a.json").write_text(json.dumps({"product": {"asin": ASIN}}), encoding="utf-8")
        self.out = self.root / "price_watch"

    def tearDown(self):
        self._tmp.cleanup()

    def _run(self, item):
        class Api:
            def get_items(self_inner, asins, resources=None):
                self.assertIn("offersV2.listings.condition", resources)
                return {"itemsResult": {"items": [item]}}
        return F.run(Api(), self.articles, self.out, sleeper=lambda s: None)

    def test_used_price_is_not_written_as_new_price(self):
        result = self._run(_item(_listing(4280, condition="Used", savings=81)))
        entry = result["items"][ASIN]
        self.assertIsNone(entry["p"])
        self.assertEqual(entry["used_p"], 4280)
        self.assertEqual(entry["cond"], "used")
        self.assertEqual(entry["avail"], amazon_condition.NEW_UNAVAILABLE_TEXT)
        self.assertNotIn("off", entry)  # 中古の割引率は捨てる
        self.assertEqual(result["stats"]["used_only"], 1)

        rows = (self.out / "history" / f"{ASIN}.jsonl").read_text(encoding="utf-8").splitlines()
        rec = json.loads(rows[-1])
        self.assertIsNone(rec["price"])
        self.assertEqual(rec["used_price"], 4280)
        self.assertEqual(rec["condition"], "used")

    def test_new_price_unchanged(self):
        result = self._run(_item(_listing(22724, avail="在庫あり。", condition="New", savings=5)))
        entry = result["items"][ASIN]
        self.assertEqual(entry["p"], 22724)
        self.assertEqual(entry["off"], 5)
        self.assertNotIn("used_p", entry)
        self.assertNotIn("used_only", result["stats"])


class PriceHistoryDedupeTest(unittest.TestCase):
    def test_used_price_change_is_recorded(self):
        with tempfile.TemporaryDirectory() as d:
            t0 = datetime(2026, 12, 1, tzinfo=timezone.utc)
            text = amazon_condition.NEW_UNAVAILABLE_TEXT
            self.assertTrue(price_history.append_price_point(
                d, ASIN, "amazon", None, text, ts=t0, used_price=4280, condition="used"))
            # 同じ中古価格は間引く
            self.assertFalse(price_history.append_price_point(
                d, ASIN, "amazon", None, text, ts=t0 + timedelta(days=1),
                used_price=4280, condition="used"))
            # 中古価格が変われば残す
            self.assertTrue(price_history.append_price_point(
                d, ASIN, "amazon", None, text, ts=t0 + timedelta(days=2),
                used_price=6400, condition="used"))
            # 新品に戻れば残す
            self.assertTrue(price_history.append_price_point(
                d, ASIN, "amazon", 22000, "在庫あり。", ts=t0 + timedelta(days=3)))
            rows = [json.loads(x) for x in pathlib.Path(d, f"{ASIN}.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertEqual([r.get("used_price") for r in rows], [4280, 6400, None])
            self.assertEqual(rows[-1]["price"], 22000)
            self.assertNotIn("condition", rows[-1])


class FetchAmazonNormalizeTest(unittest.TestCase):
    def test_used_listing(self):
        it = _item(_listing(4280, condition="Used", savings=81))
        n = fetch_amazon.normalize_api_item(it, "tag-22", "refresh")
        self.assertEqual(n["price"], 0)
        self.assertEqual(n["used_price"], 4280)
        self.assertEqual(n["condition"], "used")
        self.assertEqual(n["savings_percentage"], 0)
        self.assertEqual(n["availability"], amazon_condition.NEW_UNAVAILABLE_TEXT)

    def test_new_listing(self):
        n = fetch_amazon.normalize_api_item(_item(_listing(22724, condition="New")), "tag-22", "refresh")
        self.assertEqual(n["price"], 22724)
        self.assertNotIn("used_price", n)
        self.assertNotIn("condition", n)

    def test_condition_resource_requested(self):
        self.assertIn("offersV2.listings.condition", fetch_amazon.SEARCH_ITEM_RESOURCES)


class PriceOverlayTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.latest = pathlib.Path(self._tmp.name) / "latest.json"
        self.now = datetime(2026, 12, 2, tzinfo=timezone.utc)

    def tearDown(self):
        self._tmp.cleanup()

    def _write(self, entry):
        entry = dict(entry, ts=self.now.isoformat())
        self.latest.write_text(json.dumps({"items": {ASIN: entry}}), encoding="utf-8")
        return price_overlay.load_watch_index(self.latest, now=self.now)[ASIN]

    def test_used_observation_zeroes_frozen_new_price(self):
        obs = self._write({"p": None, "used_p": 4280, "cond": "used",
                           "avail": amazon_condition.NEW_UNAVAILABLE_TEXT})
        self.assertIsNone(obs.price)
        self.assertEqual(obs.used_price, 4280)
        amazon = {"price": 22724, "savings_percentage": 10, "availability": "在庫あり。"}
        self.assertTrue(price_overlay.apply_to_amazon_entry(amazon, obs))
        self.assertEqual(amazon["price"], 0)
        self.assertEqual(amazon["used_price"], 4280)
        self.assertEqual(amazon["condition"], "used")
        self.assertEqual(amazon["savings_percentage"], 0)
        self.assertEqual(amazon["availability"], amazon_condition.NEW_UNAVAILABLE_TEXT)

    def test_new_observation_clears_used_fields(self):
        obs = self._write({"p": 22000, "avail": "在庫あり。"})
        amazon = {"price": 0, "used_price": 4280, "condition": "used"}
        price_overlay.apply_to_amazon_entry(amazon, obs)
        self.assertEqual(amazon["price"], 22000)
        self.assertNotIn("used_price", amazon)
        self.assertNotIn("condition", amazon)


class DashboardTest(unittest.TestCase):
    def test_used_current_is_not_a_price_drop(self):
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            watch, hist = root / "price_watch", root / "price_history"
            (watch / "history").mkdir(parents=True)
            hist.mkdir()
            now = datetime(2026, 12, 2, tzinfo=timezone.utc)
            rows = [{"ts": (now - timedelta(days=n)).isoformat(), "source": "amazon",
                     "price": 22724, "availability": "在庫あり。"} for n in (60, 40, 20)]
            (hist / f"{ASIN}.jsonl").write_text(
                "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
            meta = {ASIN: {"name": "x", "brand": "y", "image": None,
                           "url": f"/products/{ASIN.lower()}/", "path": str(root / "none.json")}}

            used = {"items": {ASIN: {"p": None, "used_p": 4280, "cond": "used", "ts": now.isoformat(),
                                     "avail": amazon_condition.NEW_UNAVAILABLE_TEXT}}}
            self.assertEqual(build_price_dashboard.build_items(used, meta, watch, hist), [])

            # 対照: 新品で同じ値下がりなら採択される (判定そのものは生きている)
            drop = build_price_dashboard.evaluate_drop(
                4280, now, build_price_dashboard.load_merged_history(ASIN, watch, hist))
            self.assertIsNotNone(drop)


class PriceCardRenderTest(unittest.TestCase):
    def test_used_price_is_labelled(self):
        amz = {"price": 0, "url": f"https://www.amazon.co.jp/dp/{TB._ASIN}/",
               "availability": amazon_condition.NEW_UNAVAILABLE_TEXT,
               "used_price": 4280, "condition": "used"}
        md = TB._render(TB._data(TB._prices(amz, TB.RKT, TB.YHO)))
        self.assertIn("新品の出品なし", md)
        self.assertIn('<span class="amazon-used-price-label">中古</span> ￥4,280', md)
        self.assertIn("中古品の価格です<span class=\"amazon-used-price-nowrap\">（値下げではありません）</span>", md)
        self.assertIn("🔴 新品は在庫切れ", md)
        self.assertIn("has-used", md)
        # 答えの文でも、新品の値段と比べない
        import price_box
        answer = price_box.answer(TB._data(TB._prices(amz, TB.RKT, TB.YHO)), lambda k, e: None)
        self.assertIn("Amazon は新品が無く、中古だけです。", answer)
        self.assertNotIn("4,280", answer)

    def test_new_price_has_no_used_label(self):
        md = TB._render(TB._data(TB._prices(TB.AMZ, TB.RKT, TB.YHO)))
        self.assertNotIn("amazon-used-price", md)
        self.assertNotIn("新品の出品なし", md)


class ReviewFollowupTest(unittest.TestCase):
    """レビュー (agy / Codex) で見つかった、中古の価格・旧新品の値が漏れる経路。"""

    def _used_obs(self):
        return price_overlay.PriceObservation(
            asin=ASIN, price=None, savings_percentage=None,
            availability=amazon_condition.NEW_UNAVAILABLE_TEXT,
            observed_at="2026-12-02T00:00:00+00:00", source="price_watch",
            used_price=4280, condition="used")

    def test_build_post_drops_frozen_amazon_best_price(self):
        import build_post
        data = {"product": {"asin": ASIN, "best_price": 22724, "best_platform": "Amazon",
                            "prices": {"amazon": {"price": 22724, "loyalty_points": 227,
                                                  "free_shipping": True}}}}
        build_post._apply_price_overlay(data, {ASIN: self._used_obs()}, pathlib.Path("nonexistent"))
        product = data["product"]
        self.assertEqual(product["best_price"], 0)
        self.assertEqual(product["best_platform"], "")
        self.assertEqual(product["prices"]["amazon"]["price"], 0)
        self.assertEqual(product["prices"]["amazon"]["loyalty_points"], 0)
        self.assertFalse(product["prices"]["amazon"]["free_shipping"])

    def test_feature_lists_drop_old_savings(self):
        import build_feature_lists as BFL
        rec = BFL.ArticleRecord(asin=ASIN, slug="s", name="n", image=None, ivs_score=None,
                                ivs_100=None, best_price=22724, best_platform="Amazon",
                                amazon_url=None, savings_percentage=20, price_amazon=22724)
        BFL.overlay_current_prices([rec], pathlib.Path("nonexistent"),
                                   watch_index={ASIN: self._used_obs()})
        self.assertEqual(rec.price_amazon, 0)
        self.assertEqual(rec.savings_percentage, 0)
        self.assertFalse(rec.best_price)

    def test_discounts_do_not_fall_back_to_old_per_asin_savings(self):
        import build_discounts
        now = datetime(2026, 12, 2, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            snap = root / "per_asin" / ASIN
            snap.mkdir(parents=True)
            (snap / "amazon.json").write_text(json.dumps({
                "asin": ASIN, "fetched_at": (now - timedelta(days=3)).isoformat(),
                "item": {"price": 20000, "savings_percentage": 30}}), encoding="utf-8")
            latest = root / "latest.json"
            latest.write_text(json.dumps({"items": {ASIN: {
                "p": None, "used_p": 4280, "cond": "used", "ts": now.isoformat(),
                "avail": amazon_condition.NEW_UNAVAILABLE_TEXT}}}), encoding="utf-8")
            agg = build_discounts.aggregate(root / "per_asin", latest_path=latest, now=now)
            self.assertNotIn(ASIN, json.dumps(agg))

    def test_competitor_pool_ignores_used_price(self):
        class Api:
            def search_items(self, **kw):
                return {"searchResult": {"items": [
                    _item(_listing(4280, condition="Used"), asin="B0USED0001"),
                    _item(_listing(3000, condition="New"), asin="B0NEW00001")]}}
        from unittest import mock
        with mock.patch.dict("os.environ", {"AMAZON_PARTNER_TAG": "test-22"}):
            pool = fetch_amazon._search_competitor_pool(
                Api(), {"asin": ASIN, "title": "ワンダフルドリームタッチパソコン"}, "Toys", [])
        prices = {x["asin"]: x["price"] for x in pool}
        self.assertEqual(prices.get("B0USED0001"), 0)
        self.assertEqual(prices.get("B0NEW00001"), 3000)

    def test_per_asin_used_observation(self):
        now = datetime(2026, 12, 2, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as d:
            snap = pathlib.Path(d) / ASIN
            snap.mkdir()
            (snap / "amazon.json").write_text(json.dumps({
                "asin": ASIN, "fetched_at": now.isoformat(),
                "item": {"price": 0, "used_price": 4280, "condition": "used",
                         "availability": amazon_condition.NEW_UNAVAILABLE_TEXT}}), encoding="utf-8")
            obs = price_overlay.load_per_asin_observation(d, ASIN, now=now)
            self.assertIsNone(obs.price)
            self.assertEqual(obs.used_price, 4280)
            self.assertEqual(obs.condition, "used")


if __name__ == "__main__":
    unittest.main()
