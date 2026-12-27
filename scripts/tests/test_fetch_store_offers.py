"""fetch_store_offers.py (店ごとの確認と、JAN 1 回での確認) のテスト。

守ること:
  - 楽天は shopCode・JAN・availability=0、Yahoo は seller_id・EAN-13 の jan_code で引く
  - その店の出品 (itemCode の店コード / URL のストア ID) で、中古でないものだけ採る
  - 一時的な失敗・飛ばしたものは前の記録を変えない。見つからなければ missing を記録する
  - 同じ店の候補が複数なら、在庫あり・価格ありを優先する
  - 記録が無い・JAN が変わったものが先、あとは古い順。最近確かめたものは除く
  - 書き込みのとき、記事の対象から外れた ASIN の記録は消し、ほかは残す
  - 同じ日の 2 回目は何もしない。dry-run と 1 件も確かめられなかった回は何も書かない
  - JAN 1 回で拾う店は、見つかった店だけを記録する。30 件で切れたときは前の記録を残す
"""
from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

SCRIPTS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import fetch_store_offers as fso  # noqa: E402
import refresh_shop_prices as rsp  # noqa: E402

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
KEYS = {"rakuten_app_id": "a", "rakuten_access_key": "k", "rakuten_aff_id": "aff",
        "yahoo_client_id": "y", "vc_sid": "1", "vc_pid": "2"}
TR_URL = "https://hb.afl.rakuten.co.jp/hgc/x/?pc=https%3A%2F%2Fitem.rakuten.co.jp%2Ftoysrus%2F123%2F"
TY_URL = ("https://ck.jp.ap.valuecommerce.com/servlet/referral?sid=1&pid=2&vc_url="
          "https%3A%2F%2Fstore.shopping.yahoo.co.jp%2Ftoysrus-babierus%2F456.html")


def _resp(status, body=None):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = body
    return r


def _check(ret):
    """fso.check の代わり。JAN 1 回の方は、どの店も見つからなかったことにする。"""
    def fake(key, jan, keys):
        if key == fso.JAN_LANE and ret[0] == fso.FOUND:
            return fso.MISSING, {"items": {}, "more": False}
        return ret
    return fake


def _ritem(code="toysrus:123", name="Xライズスラッシャー", price=7480, availability=1):
    return {"itemCode": code, "itemName": name, "itemPrice": price, "availability": availability,
            "affiliateUrl": TR_URL}


class CheckRakutenTest(unittest.TestCase):
    def _call(self, resp):
        with patch.object(rsp.requests, "get", return_value=resp) as g, \
             patch.object(rsp.time, "sleep"):
            out = fso.check("toysrus_rakuten", "4904810123456", KEYS)
        return out, g

    def test_requests_shop_code_jan_and_availability_0(self):
        (outcome, item), g = self._call(_resp(200, {"Items": [_ritem()]}))
        self.assertEqual(outcome, fso.FOUND)
        self.assertEqual(item["price"], 7480)
        params = g.call_args.kwargs["params"]
        self.assertEqual(params["shopCode"], "toysrus")
        self.assertEqual(params["keyword"], "4904810123456")
        self.assertEqual(params["availability"], 0)
        self.assertEqual(params["affiliateId"], "aff")

    def test_other_shop_and_used_items_are_missing(self):
        body = {"Items": [_ritem(code="other:1"), _ritem(name="【中古】Xライズスラッシャー")]}
        (outcome, _), _g = self._call(_resp(200, body))
        self.assertEqual(outcome, fso.MISSING)

    def test_prefers_in_stock_with_price(self):
        body = {"Items": [_ritem(code="toysrus:old", availability=0),
                          _ritem(code="toysrus:zero", price=0),
                          _ritem(code="toysrus:new")]}
        (outcome, item), _g = self._call(_resp(200, body))
        self.assertEqual((outcome, item["itemCode"]), (fso.FOUND, "toysrus:new"))

    def test_404_and_empty_are_missing(self):
        self.assertEqual(self._call(_resp(404, {}))[0][0], fso.MISSING)
        self.assertEqual(self._call(_resp(200, {"Items": []}))[0][0], fso.MISSING)

    def test_failures(self):
        self.assertEqual(self._call(_resp(503, {}))[0][0], fso.FAILED)
        self.assertEqual(self._call(_resp(400, {}))[0][0], fso.SKIPPED)


class CheckYahooTest(unittest.TestCase):
    def _call(self, body, jan="490481012345"):
        with patch.object(rsp.requests, "get", return_value=_resp(200, body)) as g, \
             patch.object(rsp.time, "sleep"):
            out = fso.check("toysrus_yahoo", jan, KEYS)
        return out, g

    def test_requests_seller_and_ean13_and_wraps_vc(self):
        raw = "https://store.shopping.yahoo.co.jp/toysrus-babierus/456.html"
        (outcome, item), g = self._call({"hits": [{"url": raw, "name": "X", "price": 7480,
                                                   "inStock": True}]})
        self.assertEqual(outcome, fso.FOUND)
        self.assertIn("valuecommerce.com", item["url"])
        params = g.call_args.kwargs["params"]
        self.assertEqual(params["seller_id"], "toysrus-babierus")
        self.assertEqual(len(params["jan_code"]), 13)

    def test_other_seller_is_missing(self):
        raw = "https://store.shopping.yahoo.co.jp/tenbai/1.html"
        (outcome, _), _g = self._call({"hits": [{"url": raw, "name": "X", "price": 17480}]})
        self.assertEqual(outcome, fso.MISSING)

    def test_out_of_stock(self):
        raw = "https://store.shopping.yahoo.co.jp/toysrus-babierus/456.html"
        (_o, item), _g = self._call({"hits": [{"url": raw, "name": "X", "price": 7480,
                                               "inStock": False}]})
        self.assertEqual(item["availability"], "outofstock")


class ApplyTest(unittest.TestCase):
    def test_found_missing_and_failures(self):
        iso = NOW.isoformat()
        rec = fso.apply_result(None, fso.FOUND, {"price": 7480, "url": TR_URL, "title": "X"}, "j", iso)
        self.assertEqual((rec["status"], rec["price"], rec["checked_at"]), ("found", 7480, iso))
        self.assertEqual(fso.apply_result(rec, fso.MISSING, None, "j", iso)["status"], "missing")
        self.assertIs(fso.apply_result(rec, fso.FAILED, None, "j", iso), rec)
        self.assertIs(fso.apply_result(rec, fso.SKIPPED, None, "j", iso), rec)
        # 金額の無い「見つかった」は記録を変えない
        self.assertIs(fso.apply_result(rec, fso.FOUND, {"price": 0, "url": TR_URL}, "j", iso), rec)


class PickTest(unittest.TestCase):
    def test_new_and_jan_changed_first_then_oldest_skip_recent_and_matched(self):
        # targets の並びは記事の新しい順 (collect_targets が並べる)
        targets = {"A": "1", "B": "2", "C": "3", "D": "4", "E": "5"}
        old = (NOW - timedelta(days=30)).isoformat()
        older = (NOW - timedelta(days=40)).isoformat()
        recent = (NOW - timedelta(days=2)).isoformat()
        records = {
            "A": {"toysrus_rakuten": {"jan": "1", "checked_at": old}},
            "B": {"toysrus_rakuten": {"jan": "2", "checked_at": older}},
            "C": {"toysrus_rakuten": {"jan": "3", "checked_at": recent}},
            "D": {"toysrus_rakuten": {"jan": "old-jan", "checked_at": recent}},
        }
        got = fso.pick(records, "toysrus_rakuten", targets, NOW, 10, fso.MIN_AGE_DAYS)
        self.assertEqual(got, ["D", "E", "B", "A"])
        self.assertEqual(fso.pick(records, "toysrus_rakuten", targets, NOW, 2,
                                  fso.MIN_AGE_DAYS), ["D", "E"])

    def test_collect_targets_needs_rollout_date_and_jan(self):
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            arts, per = root / "articles", root / "per_asin"
            arts.mkdir()
            for asin, date, jan in (("B0AAAAAAAA", "2026-11-01", "4900000000001"),
                                    ("B0BBBBBBBB", "2026-07-01", "4900000000002"),
                                    ("B0CCCCCCCC", "2026-11-01", "")):
                (arts / f"x-{asin}.json").write_text(json.dumps({"date": date}), encoding="utf-8")
                (per / asin).mkdir(parents=True)
                (per / asin / "amazon.json").write_text(
                    json.dumps({"item": {"jan_code": jan}}), encoding="utf-8")
            (arts / "x-B0AAAAAAAA.seo.json").write_text("{}", encoding="utf-8")
            self.assertEqual(fso.collect_targets(arts, per), {"B0AAAAAAAA": "4900000000001"})

    def test_collect_targets_newest_article_first(self):
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            arts, per = root / "articles", root / "per_asin"
            arts.mkdir()
            for asin, date in (("B0AAAAAAAA", "2026-09-01"), ("B0BBBBBBBB", "2026-11-20"),
                               ("B0CCCCCCCC", "2026-10-01"), ("B0DDDDDDDD", "Nov 2026")):
                (arts / f"x-{asin}.json").write_text(json.dumps({"date": date}), encoding="utf-8")
                (per / asin).mkdir(parents=True)
                (per / asin / "amazon.json").write_text(
                    json.dumps({"item": {"jan_code": "4900000000001"}}), encoding="utf-8")
            targets = fso.collect_targets(arts, per)
            self.assertEqual(list(targets), ["B0BBBBBBBB", "B0CCCCCCCC", "B0AAAAAAAA"])
            # まだ確かめていないものは、この並び (記事の新しい順) のまま取る
            self.assertEqual(fso.pick({}, "toysrus_rakuten", targets, NOW, 2, fso.MIN_AGE_DAYS),
                             ["B0BBBBBBBB", "B0CCCCCCCC"])


class RunTest(unittest.TestCase):
    def test_intervals_and_records(self):
        clock = {"t": 0.0}

        def fake_check(key, jan, keys):
            if key == "toysrus_rakuten":
                return fso.FOUND, {"price": 7480, "url": TR_URL}
            return fso.FAILED, None

        def sleep(s):
            clock["t"] += s

        records = {"B": {"toysrus_yahoo": {"status": "found", "price": 1}}}
        prog = {"applied": 0}
        with patch.object(fso, "check", side_effect=fake_check):
            stats = fso.run({"toysrus_rakuten": ["A", "B"], "toysrus_yahoo": ["B"]}, records,
                            {"A": "1", "B": "2"}, KEYS, deadline=999, dry_run=False,
                            now_iso=NOW.isoformat(), clock=lambda: clock["t"], sleep=sleep,
                            progress=prog)
        self.assertEqual(records["A"]["toysrus_rakuten"]["price"], 7480)
        self.assertEqual(records["B"]["toysrus_yahoo"], {"status": "found", "price": 1})
        self.assertEqual(prog["applied"], 2)
        self.assertEqual(stats["toysrus_yahoo"][fso.FAILED], 1)
        self.assertGreaterEqual(clock["t"], rsp.RAKUTEN_INTERVAL)

    def test_rate_limited_stops_store(self):
        with patch.object(fso, "check", side_effect=rsp.RateLimited("x")):
            stats = fso.run({"toysrus_rakuten": ["A", "B"]}, {}, {"A": "1", "B": "2"}, KEYS,
                            deadline=999, dry_run=False, now_iso=NOW.isoformat(),
                            clock=lambda: 0.0, sleep=lambda s: None)
        self.assertEqual(stats["toysrus_rakuten"], {"rate_limited": 1, "left": 1})

    def test_rate_limited_stops_the_whole_mall(self):
        # 2 つの列が同じ楽天のキーを使う。片方で 429 が続いたら、もう片方も呼ばない
        with patch.object(fso, "check", side_effect=rsp.RateLimited("x")) as c:
            fso.run({"toysrus_rakuten": ["A"], fso.JAN_LANE: ["A", "B"]}, {}, {"A": "1", "B": "2"}, KEYS,
                    deadline=999, dry_run=False, now_iso=NOW.isoformat(), clock=lambda: 0.0, sleep=lambda s: None)
        self.assertEqual(c.call_count, 1)

    def test_jan_lane_drops_the_old_jan_and_keeps_a_price_less_answer(self):
        key = next(iter(fso.JAN_STORES.values()))
        old = {"status": "found", "price": 1, "jan": "1", "url": TR_URL, "checked_at": "x"}
        for result, jan, left in (({"items": {}, "more": True}, "2", False), ({"items": {}, "more": True}, "1", True),
                                  ({"items": {}, "more": False}, "1", False),
                                  ({"items": {key: {"price": 0, "url": TR_URL}}, "more": False}, "1", True)):
            rec = {key: dict(old)}
            self.assertTrue(fso.apply_jan_result(rec, fso.FOUND, result, jan, NOW.isoformat()))
            self.assertEqual(key in rec, left, (result, jan))

    def test_dry_run_changes_nothing(self):
        records = {}
        with patch.object(fso, "check", return_value=(fso.FOUND, {"price": 1, "url": TR_URL})):
            fso.run({"toysrus_rakuten": ["A"]}, records, {"A": "1"}, KEYS, deadline=999,
                    dry_run=True, now_iso=NOW.isoformat(), clock=lambda: 0.0, sleep=lambda s: None)
        self.assertEqual(records, {})


class MainTest(unittest.TestCase):
    def _setup(self, root: pathlib.Path):
        (root / "data/articles").mkdir(parents=True)
        per = root / "data/raw/per_asin/B0AAAAAAAA"
        per.mkdir(parents=True)
        (per / "amazon.json").write_text(json.dumps({"item": {"jan_code": "4900000000001"}}),
                                         encoding="utf-8")
        (root / "data/articles/x-B0AAAAAAAA.json").write_text(json.dumps({"date": "2026-11-01"}),
                                                              encoding="utf-8")
        for f in ("rakuten_matched.json", "yahoo_matched.json"):
            (root / "data/raw" / f).write_text(json.dumps({"items": []}), encoding="utf-8")

    def _main(self, root, argv, check_ret):
        env = {"RAKUTEN_APP_ID": "a", "RAKUTEN_ACCESS_KEY": "k", "YAHOO_CLIENT_ID": "y"}
        cwd = os.getcwd()
        os.chdir(root)
        try:
            with patch.dict(os.environ, env), \
                 patch.object(fso, "check", side_effect=_check(check_ret)) as c, \
                 patch.object(fso.time, "sleep"):
                fso.main(argv)
            return c
        finally:
            os.chdir(cwd)

    def test_write_then_same_day_skips(self):
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            self._setup(root)
            self._main(root, ["--write"], (fso.FOUND, {"price": 7480, "url": TR_URL}))
            out = json.loads((root / "data/raw/store_offers.json").read_text(encoding="utf-8"))
            self.assertEqual(out["items"]["B0AAAAAAAA"]["toysrus_rakuten"]["status"], "found")
            c = self._main(root, ["--write"], (fso.FOUND, {"price": 7480, "url": TR_URL}))
            c.assert_not_called()

    def test_write_drops_records_outside_targets_and_keeps_others(self):
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            self._setup(root)
            # 今の時刻で書く。fso.main は本物の現在時刻と比べるので、固定の NOW だと
            # MIN_AGE_DAYS を過ぎた日から Yahoo を呼び直して落ちる (2026-12-07 12:00 UTC に発火)
            iso = datetime.now(timezone.utc).isoformat()
            prev = {"items": {
                "B0AAAAAAAA": {"toysrus_yahoo": {"status": "found", "price": 1, "jan": "4900000000001",
                                                 "checked_at": iso}},
                "B0ZZZZZZZZ": {"toysrus_rakuten": {"status": "found", "price": 1}},
            }}
            (root / "data/raw/store_offers.json").write_text(json.dumps(prev), encoding="utf-8")
            self._main(root, ["--write"], (fso.FOUND, {"price": 7480, "url": TR_URL}))
            items = json.loads((root / "data/raw/store_offers.json").read_text(encoding="utf-8"))["items"]
            self.assertEqual(set(items), {"B0AAAAAAAA"})
            self.assertEqual(items["B0AAAAAAAA"]["toysrus_rakuten"]["price"], 7480)
            # Yahoo は最近確かめたので呼ばず、記録はそのまま
            self.assertEqual(items["B0AAAAAAAA"]["toysrus_yahoo"]["price"], 1)

    def test_all_failed_and_dry_run_write_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            self._setup(root)
            self._main(root, ["--write"], (fso.FAILED, None))
            self.assertFalse((root / "data/raw/store_offers.json").exists())
            self._main(root, [], (fso.FOUND, {"price": 7480, "url": TR_URL}))
            self.assertFalse((root / "data/raw/store_offers.json").exists())


class GapsTest(unittest.TestCase):
    """2026-11-29 の事後確認でカバレッジが無かった分岐。"""

    def _yahoo(self, resp):
        with patch.object(rsp.requests, "get", return_value=resp), patch.object(rsp.time, "sleep"):
            return fso.check("toysrus_yahoo", "490481012345", KEYS)

    def test_yahoo_failure_is_failed_and_bad_request_is_skipped(self):
        # 失敗を「出品なし」と取り違えると、前の found が missing に上書きされる
        self.assertEqual(self._yahoo(_resp(503, {}))[0], fso.FAILED)
        self.assertEqual(self._yahoo(_resp(400, {}))[0], fso.SKIPPED)
        prev = {"status": "found", "price": 1}
        for outcome in (fso.FAILED, fso.SKIPPED):
            self.assertIs(fso.apply_result(prev, outcome, None, "1", NOW.isoformat()), prev)

    def test_deadline_stops_and_leaves_rest(self):
        records = {}
        with patch.object(fso, "check", return_value=(fso.FOUND, {"price": 1, "url": TR_URL})) as c:
            fso.run({"toysrus_rakuten": ["A", "B"]}, records, {"A": "1", "B": "2"}, KEYS,
                    deadline=-1, dry_run=False, now_iso=NOW.isoformat(),
                    clock=lambda: 0.0, sleep=lambda s: None)
        c.assert_not_called()
        self.assertEqual(records, {})

    def test_missing_yahoo_key_skips_only_yahoo(self):
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            MainTest._setup(None, root)
            env = {"RAKUTEN_APP_ID": "a", "RAKUTEN_ACCESS_KEY": "k", "YAHOO_CLIENT_ID": ""}
            cwd = os.getcwd()
            os.chdir(root)
            try:
                with patch.dict(os.environ, env), \
                     patch.object(fso, "check", side_effect=_check((fso.FOUND, {"price": 7480, "url": TR_URL}))) as c, \
                     patch.object(fso.time, "sleep"):
                    fso.main(["--write"])
            finally:
                os.chdir(cwd)
            self.assertEqual({call.args[0] for call in c.call_args_list}, {"toysrus_rakuten", fso.JAN_LANE})
            items = json.loads((root / "data/raw/store_offers.json").read_text(encoding="utf-8"))["items"]
            self.assertEqual(set(items["B0AAAAAAAA"]), {"toysrus_rakuten", fso.JAN_LANE})

    def test_unknown_store_records_are_dropped_on_write(self):
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            MainTest._setup(None, root)
            prev = {"items": {"B0AAAAAAAA": {"old_store": {"status": "found", "price": 1}}}}
            (root / "data/raw/store_offers.json").write_text(json.dumps(prev), encoding="utf-8")
            MainTest._main(None, root, ["--write"], (fso.FOUND, {"price": 7480, "url": TR_URL}))
            items = json.loads((root / "data/raw/store_offers.json").read_text(encoding="utf-8"))["items"]
            self.assertNotIn("old_store", items["B0AAAAAAAA"])

    def test_collect_targets_skips_broken_files(self):
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            arts = root / "articles"
            arts.mkdir()
            (arts / "x-B0AAAAAAAA.json").write_text("{broken", encoding="utf-8")
            (arts / "no-asin-here.json").write_text("{}", encoding="utf-8")
            self.assertEqual(fso.collect_targets(arts, root / "per_asin"), {})
            self.assertEqual(fso.collect_targets(root / "nope", root / "per_asin"), {})

class JanLaneTest(unittest.TestCase):
    """楽天全体に JAN で 1 回聞いて、一覧の店をまとめて拾う方。"""

    JAN = "4904810123456"

    def _call(self, items):
        with patch.object(rsp.requests, "get", return_value=_resp(200, {"Items": items})) as g, \
             patch.object(rsp.time, "sleep"):
            out = fso.check(fso.JAN_LANE, self.JAN, KEYS)
        return out, g

    def test_one_request_picks_every_listed_store(self):
        (outcome, got), g = self._call([_ritem(code="biccamera:1", price=900), _ritem(code="edion:2", price=950),
                                        _ritem(code="unknown-shop:3", price=100)])
        self.assertEqual(g.call_count, 1)
        self.assertNotIn("shopCode", g.call_args.kwargs["params"])
        self.assertEqual(outcome, fso.FOUND)
        self.assertEqual({k: i["price"] for k, i in got["items"].items()},
                         {fso.JAN_STORES["biccamera"]: 900, fso.JAN_STORES["edion"]: 950})
        self.assertFalse(got["more"])

    def test_full_page_is_marked_as_more(self):
        (outcome, got), _ = self._call([_ritem(code=f"other{i}:1") for i in range(fso.JAN_HITS)])
        self.assertEqual((outcome, got), (fso.MISSING, {"items": {}, "more": True}))

    def test_apply_keeps_old_record_only_when_page_was_full(self):
        bic = fso.JAN_STORES["biccamera"]
        old = {"status": "found", "price": 1, "jan": self.JAN}
        rec = {bic: dict(old)}
        self.assertTrue(fso.apply_jan_result(rec, fso.MISSING, {"items": {}, "more": True}, self.JAN, "t"))
        self.assertEqual(rec[bic], old)
        fso.apply_jan_result(rec, fso.MISSING, {"items": {}, "more": False}, self.JAN, "t")
        self.assertNotIn(bic, rec)
        self.assertEqual(rec[fso.JAN_LANE]["checked_at"], "t")

    def test_failure_changes_nothing(self):
        rec = {}
        self.assertFalse(fso.apply_jan_result(rec, fso.FAILED, None, self.JAN, "t"))
        self.assertEqual(rec, {})

    def test_interval_is_shared_by_lanes_of_the_same_mall(self):
        # 同じキーを使うので、トイザらスと JAN の 2 本を足しても楽天の間隔は 1 本ぶん
        now = [0.0]
        calls = []

        def fake(key, jan, keys):
            calls.append((key, now[0]))
            return fso.MISSING, ({"items": {}, "more": False} if key == fso.JAN_LANE else None)

        def sleep(s):
            now[0] += s
        with patch.object(fso, "check", side_effect=fake):
            fso.run({"toysrus_rakuten": ["A", "B"], fso.JAN_LANE: ["A", "B"]}, {}, {"A": "1", "B": "2"}, KEYS,
                    deadline=9999, dry_run=False, now_iso=NOW.isoformat(), clock=lambda: now[0], sleep=sleep)
        times = [t for _, t in calls]
        self.assertEqual(len(times), 4)
        gaps = [b - a for a, b in zip(times, times[1:])]
        self.assertEqual(len(set(round(g, 6) for g in gaps)), 1)
        self.assertGreater(gaps[0], 0)


if __name__ == "__main__":
    unittest.main()
