"""在庫切れのマッチの探し直しと、Yahoo の JAN 検索で在庫のある出品を選ぶこと。"""
from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

import fetch_cross_search as fcs  # noqa: E402

NOW = datetime(2026, 12, 11, 0, 0, tzinfo=timezone.utc)


def _iso(days_ago: float) -> str:
    return (NOW - timedelta(days=days_ago)).isoformat()


class YahooJanPickTest(unittest.TestCase):
    def _search(self, items):
        with patch.object(fcs, "_yahoo_query", return_value=items), \
             patch.object(fcs.time, "sleep"):
            return fcs.search_yahoo("kw", "cid", jan_code="4900000000001", asin="B0TEST0001")

    def test_prefers_in_stock_listing(self):
        best = self._search([
            {"title": "A", "price": 5980, "url": "a", "availability": "outofstock"},
            {"title": "B", "price": 7480, "url": "b", "availability": "instock"},
        ])
        self.assertEqual(best["url"], "b")
        self.assertEqual(best["_match_method"], "jan")

    def test_all_out_of_stock_falls_back_to_first(self):
        best = self._search([
            {"title": "A", "price": 5980, "url": "a", "availability": "outofstock"},
            {"title": "B", "price": 7480, "url": "b", "availability": "outofstock"},
        ])
        self.assertEqual(best["url"], "a")

    def test_all_in_stock_keeps_first(self):
        best = self._search([
            {"title": "A", "price": 5980, "url": "a", "availability": "instock"},
            {"title": "B", "price": 4000, "url": "b", "availability": "instock"},
        ])
        self.assertEqual(best["url"], "a")


def _targets(*asins, force=()):
    return {a: ("題", a in force, "") for a in asins}


class PickOosTest(unittest.TestCase):
    def _e(self, asin, avail="outofstock", **kw):
        return {"matched_asin": asin, "title": "t", "price": 100, "url": "u", "availability": avail, **kw}

    def test_picks_only_live_out_of_stock_in_targets(self):
        index = {
            "A": self._e("A"),
            "B": self._e("B", avail="instock"),
            "C": self._e("C", _gone_at=_iso(1)),
            "D": self._e("D"),  # targets に無い
        }
        self.assertEqual(fcs._pick_oos_research(index, _targets("A", "B", "C"), NOW), {"A"})

    def test_force_refresh_asin_does_not_use_a_slot(self):
        index = {a: self._e(a) for a in ("A", "B")}
        self.assertEqual(fcs._pick_oos_research(index, _targets("A", "B", force={"B"}), NOW), {"A"})

    def test_recently_researched_is_skipped_and_oldest_first(self):
        index = {
            "A": self._e("A", **{fcs.OOS_STAMP: _iso(1)}),
            "B": self._e("B", **{fcs.OOS_STAMP: _iso(5)}),
            "C": self._e("C"),
            "D": self._e("D", **{fcs.OOS_STAMP: _iso(10)}),
        }
        self.assertEqual(fcs._pick_oos_research(index, _targets("A", "B", "C", "D"), NOW, max_n=2), {"C", "D"})

    def test_never_researched_newest_asin_first(self):
        index = {a: self._e(a) for a in ("B0AAAAAAAA", "B0HZZZZZZZ", "B0GMMMMMMM")}
        self.assertEqual(fcs._pick_oos_research(index, _targets(*index), NOW, max_n=2),
                         {"B0HZZZZZZZ", "B0GMMMMMMM"})

    def test_replacement_rules(self):
        old_jan = {"_match_method": "jan"}
        self.assertTrue(fcs._oos_replacement_ok(old_jan, {"availability": "instock", "_match_method": "jan"}))
        self.assertFalse(fcs._oos_replacement_ok(old_jan, {"availability": "outofstock", "_match_method": "jan"}))
        self.assertFalse(fcs._oos_replacement_ok(old_jan, {"availability": "instock", "_match_method": "text"}))
        self.assertTrue(fcs._oos_replacement_ok({"_match_method": "text"},
                                                {"availability": "instock", "_match_method": "text"}))
        self.assertTrue(fcs._oos_replacement_ok({"_match_method": "jan_ichiba"},
                                                {"availability": "instock", "_match_method": "jan_ichiba"}))


class MainFlowOosTest(unittest.TestCase):
    """main() で、在庫切れのマッチだけを探し直し、在庫のある結果でだけ置き換える。"""

    OOS_HIT = "B0OOSHIT01"    # 在庫切れのマッチ。探すと在庫のある出品が見つかる
    OOS_MISS = "B0OOSMIS01"   # 在庫切れのマッチ。探しても在庫切れしか無い
    INSTOCK = "B0INSTOCK1"    # 在庫のあるマッチ。探さない

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self._tmp.name)
        self.raw = self.root / "data" / "raw"
        (self.raw / "per_asin").mkdir(parents=True)
        arts = self.root / "data" / "articles"
        arts.mkdir(parents=True)
        (self.raw / "amazon.json").write_text(json.dumps({"items": []}), encoding="utf-8")
        entries = []
        for asin in (self.OOS_HIT, self.OOS_MISS, self.INSTOCK):
            (arts / f"{asin}.json").write_text(json.dumps(
                {"product": {"name": f"記事の商品 {asin}"}}, ensure_ascii=False), encoding="utf-8")
            entries.append({"matched_asin": asin, "title": "古い", "price": 1000, "url": f"old-{asin}",
                            "_match_method": "jan",
                            "availability": "instock" if asin == self.INSTOCK else "outofstock"})
        for name in ("rakuten_matched.json", "yahoo_matched.json"):
            (self.raw / name).write_text(json.dumps({"items": entries}), encoding="utf-8")
        self._cwd = os.getcwd()
        os.chdir(self.root)

    def tearDown(self):
        os.chdir(self._cwd)
        self._tmp.cleanup()

    def _run(self, argv=(), env=None, fail=()):
        calls = []

        def fake_search(shop):
            def _f(keyword, *a, asin="", **k):
                calls.append((shop, asin))
                if fail == "first-yahoo" and shop == "yahoo" and \
                        sum(1 for c in calls if c[0] == "yahoo") == 1:
                    fcs._TRANSIENT_FAILURES += 1
                    return None
                if not isinstance(fail, str) and (shop, asin) in fail:
                    fcs._TRANSIENT_FAILURES += 1
                    return None
                avail = "instock" if asin == self.OOS_HIT else "outofstock"
                return {"title": "新しい", "price": 1200, "url": f"new-{asin}",
                        "_match_method": "jan", "availability": avail}
            return _f

        env = {"RAKUTEN_APP_ID": "x", "YAHOO_CLIENT_ID": "y"} if env is None else env
        with patch.dict(os.environ, env), \
             patch.object(fcs, "search_rakuten_tiered", side_effect=fake_search("rakuten")), \
             patch.object(fcs, "search_yahoo", side_effect=fake_search("yahoo")), \
             patch.object(fcs.time, "sleep"), \
             patch.object(sys, "argv", ["fetch_cross_search.py", *argv]):
            fcs.main()
        return calls

    def _load(self, name):
        items = json.loads((self.raw / name).read_text(encoding="utf-8"))["items"]
        return {e["matched_asin"]: e for e in items}

    def test_researches_out_of_stock_and_replaces_only_with_in_stock(self):
        calls = self._run()
        for shop in ("rakuten", "yahoo"):
            self.assertIn((shop, self.OOS_HIT), calls)
            self.assertIn((shop, self.OOS_MISS), calls)
            self.assertNotIn((shop, self.INSTOCK), calls)
        for name in ("rakuten_matched.json", "yahoo_matched.json"):
            got = self._load(name)
            self.assertEqual(got[self.OOS_HIT]["url"], f"new-{self.OOS_HIT}")
            self.assertEqual(got[self.OOS_HIT]["availability"], "instock")
            self.assertEqual(got[self.OOS_MISS]["url"], f"old-{self.OOS_MISS}")  # 在庫切れで置き換えない
            self.assertIn(fcs.OOS_STAMP, got[self.OOS_MISS])
            self.assertEqual(got[self.INSTOCK]["url"], f"old-{self.INSTOCK}")

        # 残したものは OOS_RESEARCH_DAYS 日は探さない
        again = self._run()
        self.assertNotIn(("yahoo", self.OOS_MISS), again)
        self.assertNotIn(("rakuten", self.OOS_MISS), again)

    def test_missing_key_does_not_stamp(self):
        calls = self._run(env={"RAKUTEN_APP_ID": "", "YAHOO_CLIENT_ID": "y"})
        self.assertFalse([c for c in calls if c[0] == "rakuten"])
        self.assertNotIn(fcs.OOS_STAMP, self._load("rakuten_matched.json")[self.OOS_MISS])
        self.assertIn(fcs.OOS_STAMP, self._load("yahoo_matched.json")[self.OOS_MISS])

    def test_transient_failure_does_not_stamp_and_halts_shop(self):
        # 最初の Yahoo の呼び出しが一時的に失敗したら、この回の Yahoo の探し直しは打ち切る
        calls = self._run(fail="first-yahoo")
        yahoo_calls = [a for s, a in calls if s == "yahoo"]
        self.assertEqual(len(yahoo_calls), 1)
        self.assertEqual(len([a for s, a in calls if s == "rakuten"]), 2)  # 楽天は続ける
        yahoo = self._load("yahoo_matched.json")
        for asin in (self.OOS_HIT, self.OOS_MISS):
            self.assertNotIn(fcs.OOS_STAMP, yahoo[asin])
            self.assertEqual(yahoo[asin]["url"], f"old-{asin}")
        again = self._run()
        self.assertIn(("yahoo", yahoo_calls[0]), again)  # 次の回にまた探す

    def test_cap_per_run(self):
        with patch.object(fcs, "OOS_RESEARCH_MAX", 1):
            calls = self._run()
        # ASIN の降順で 1 件だけ (OOS_MISS > OOS_HIT)
        self.assertEqual([a for s, a in calls if s == "yahoo"], [self.OOS_MISS])
        self.assertEqual([a for s, a in calls if s == "rakuten"], [self.OOS_MISS])

    def test_low_confidence_mode_does_not_research_out_of_stock(self):
        with patch("build_post._matched_passes_quality", return_value=True):
            calls = self._run(argv=["--re-search-low-confidence"])
        self.assertNotIn(("yahoo", self.OOS_MISS), calls)

    def test_asins_mode_keeps_old_behavior(self):
        calls = self._run(argv=["--asins", self.INSTOCK])
        self.assertEqual({a for _, a in calls}, {self.INSTOCK})


if __name__ == "__main__":
    unittest.main()
