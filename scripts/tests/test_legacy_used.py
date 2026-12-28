"""12-04 より前の価格履歴に混ざった中古の価格を読むときに見分ける (legacy_used.py)。

実例: B07NVJLSVQ は新品 22,000 円台のあと、中古の出品者が入れ替わって
4,525 / 4,280 / 4,780 円と毎回違う値段で記録され、12-04 の初回観測で中古 6,400 円と
分かった。商品ページは「最安 ¥4,280」を出していた。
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

import amazon_condition  # noqa: E402
import build_post  # noqa: E402
import build_price_dashboard  # noqa: E402
import legacy_used as L  # noqa: E402
import price_chart  # noqa: E402
import where_to_buy_format  # noqa: E402

ASIN = "B07NVJLSVQ"
CUT = L.CUTOVER
STOCKED = "在庫あり。"
ONE_LEFT = "残り1点 ご注文はお早めに"


def ts(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S+00:00")


def days_before_cut(d: float) -> datetime:
    return CUT - timedelta(days=d)


def priced(dt: datetime, price: int, availability: str = ONE_LEFT) -> dict:
    return {"ts": ts(dt), "source": "amazon", "price": price, "availability": availability}


def oos(dt: datetime) -> dict:
    return {"ts": ts(dt), "source": "amazon", "price": None, "availability": "一時的に在庫切れ"}


def used(dt: datetime, used_price: int) -> dict:
    return {"ts": ts(dt), "source": "amazon", "price": None, "used_price": used_price,
            "condition": "used", "availability": amazon_condition.NEW_UNAVAILABLE_TEXT}


def new_after(dt: datetime, price: int) -> dict:
    return priced(dt, price, STOCKED)


class LanesMixin:
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        root = pathlib.Path(self._tmp.name)
        self.watch_dir = root / "price_watch"
        self.w = self.watch_dir / "history"
        self.h = root / "price_history"
        self.w.mkdir(parents=True)
        self.h.mkdir(parents=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def write(self, lane: pathlib.Path, rows: list, asin: str = ASIN) -> None:
        with open(lane / f"{asin}.jsonl", "a", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")

    def suspects(self, asin: str = ASIN) -> list:
        return [s["price"] for s in L.suspect_points(asin, self.h, self.w)]


def wonder_rows() -> list:
    """B07NVJLSVQ 型: 在庫ありの新品 → 1 点ものの中古が毎回違う値段 → 12-04 に中古と判明。"""
    rows = [priced(days_before_cut(60 - i * 5), 22000 + i * 100, STOCKED) for i in range(6)]
    rows += [priced(days_before_cut(28), 22724, "通常2～3日以内に発送します。")]
    rows += [priced(days_before_cut(20), 4525), priced(days_before_cut(12), 4280),
             priced(days_before_cut(5), 4780)]
    rows += [used(CUT + timedelta(minutes=9), 6400)]
    return rows


class DetectTest(LanesMixin, unittest.TestCase):
    def test_reseller_prices_never_matching_are_caught_by_tail(self):
        self.write(self.w, wonder_rows())
        self.assertEqual(self.suspects(), [4525, 4280, 4780])

    def test_used_price_match_catches_long_run_that_pollutes_median(self):
        # B07MW7C5JR 型: 中古と同じ値段が長く続き、中央値そのものが中古の値段に寄っている。
        # B (中央値比) では拾えないが、A (中古の価格と一致) で拾う。
        rows = [priced(days_before_cut(44 - i * 3), 3180) for i in range(12)]
        rows += [used(CUT + timedelta(hours=1), 3180)]
        self.write(self.w, rows)
        self.assertEqual(self.suspects(), [3180] * 12)

    def test_used_more_expensive_than_new_is_removed(self):
        # B07ZKJQ5F6 型: 新品 2,100〜2,300 → 中古 6,980。最高値に出ていた。
        rows = [priced(days_before_cut(40 - i * 3), 2100 + (i % 3) * 100, STOCKED) for i in range(6)]
        rows += [priced(days_before_cut(15 - i * 3), 6980) for i in range(4)]
        rows += [used(CUT + timedelta(hours=1), 6980)]
        self.write(self.w, rows)
        self.assertEqual(self.suspects(), [6980] * 4)

    def test_stops_at_new_stock_signal(self):
        rows = [priced(days_before_cut(30), 3000), new_after(days_before_cut(20), 3000),
                priced(days_before_cut(10), 3000), used(CUT + timedelta(hours=1), 3000)]
        self.write(self.w, rows)
        # 「在庫あり」の行とそれより前は新品の期間なので外さない
        self.assertEqual(self.suspects(), [3000])

    def test_remaining_two_or_more_is_new_stock_signal(self):
        rows = [priced(days_before_cut(20), 3000, "残り3点 ご注文はお早めに"),
                priced(days_before_cut(10), 3000), used(CUT + timedelta(hours=1), 3000)]
        self.write(self.w, rows)
        self.assertEqual(self.suspects(), [3000])

    def test_stops_at_out_of_stock_gap_over_seven_days(self):
        rows = [priced(days_before_cut(30), 3000), oos(days_before_cut(20)),
                priced(days_before_cut(10), 3000), used(CUT + timedelta(hours=1), 3000)]
        self.write(self.w, rows)
        self.assertEqual(self.suspects(), [3000])

    def test_short_out_of_stock_does_not_stop(self):
        rows = [priced(days_before_cut(12), 3000), oos(days_before_cut(9)),
                priced(days_before_cut(8), 3000), used(CUT + timedelta(hours=1), 3000)]
        self.write(self.w, rows)
        self.assertEqual(self.suspects(), [3000, 3000])

    def test_long_out_of_stock_measured_from_its_first_row(self):
        # 在庫切れが 2 行 (6 日おきの記録) で計 11.9 日。最後の在庫切れの行から測ると 7 日以下に見える
        rows = [priced(days_before_cut(25), 3000), oos(days_before_cut(24)), oos(days_before_cut(18)),
                priced(days_before_cut(12.1), 3000), used(CUT + timedelta(hours=1), 3000)]
        self.write(self.w, rows)
        self.assertEqual(self.suspects(), [3000])

    def test_out_of_stock_right_before_cutover_is_measured_to_trigger(self):
        rows = [priced(days_before_cut(20), 3000), oos(days_before_cut(18)),
                used(CUT + timedelta(hours=1), 3000)]
        self.write(self.w, rows)
        self.assertEqual(self.suspects(), [])

    def test_long_quiet_period_before_short_out_of_stock_does_not_stop(self):
        # 8 日値動きなし → 在庫切れ 1 日 → 価格。在庫切れは 1 日なので止めない
        rows = [priced(days_before_cut(20), 3000), oos(days_before_cut(12)),
                priced(days_before_cut(11), 3000), used(CUT + timedelta(hours=1), 3000)]
        self.write(self.w, rows)
        self.assertEqual(self.suspects(), [3000, 3000])

    def test_lookback_is_capped_at_45_days(self):
        rows = [priced(days_before_cut(50), 3000), priced(days_before_cut(40), 3000),
                used(CUT + timedelta(hours=1), 3000)]
        self.write(self.w, rows)
        self.assertEqual(self.suspects(), [3000])

    def test_out_of_stock_before_first_used_is_skipped(self):
        rows = [priced(days_before_cut(10), 3000), oos(CUT + timedelta(hours=1)),
                used(CUT + timedelta(days=1), 3000)]
        self.write(self.w, rows)
        self.assertEqual(self.suspects(), [3000])

    def test_post_cutover_out_of_stock_counts_toward_gap(self):
        rows = [priced(days_before_cut(3), 3000), oos(days_before_cut(1)),
                used(CUT + timedelta(days=6.5), 3000)]
        self.write(self.w, rows)
        # 在庫切れ 7.5 日 (切替前から切替後へ続く) → 止める
        self.assertEqual(self.suspects(), [])

    def test_trigger_after_seven_days_is_ignored(self):
        rows = [priced(days_before_cut(10), 3000), used(CUT + timedelta(days=8), 3000)]
        self.write(self.w, rows)
        self.assertEqual(self.suspects(), [])

    def test_first_observation_new_means_no_trigger(self):
        rows = [priced(days_before_cut(10), 3000), new_after(CUT + timedelta(hours=1), 5000),
                used(CUT + timedelta(days=2), 3000)]
        self.write(self.w, rows)
        self.assertEqual(self.suspects(), [])

    def test_new_only_dip_is_untouched(self):
        # 中古と確認されていない商品の値下がりは、形が似ていても触らない
        rows = [priced(days_before_cut(40 - i * 5), 10000, STOCKED) for i in range(6)]
        rows += [priced(days_before_cut(3), 4000), new_after(CUT + timedelta(hours=1), 4000)]
        self.write(self.w, rows)
        self.assertEqual(self.suspects(), [])

    def test_first_observation_is_taken_across_both_lanes(self):
        # 週次レーンの切替後の新品の観測が日次レーンの中古より先 → 対象外
        self.write(self.w, [priced(days_before_cut(10), 3000), used(CUT + timedelta(hours=5), 3000)])
        self.write(self.h, [new_after(CUT + timedelta(hours=1), 6000)])
        self.assertEqual(self.suspects(), [])

    def test_legacy_rows_from_both_lanes_are_merged(self):
        self.write(self.h, [priced(days_before_cut(20), 3000)])
        self.write(self.w, [new_after(days_before_cut(30), 3000), priced(days_before_cut(10), 3000),
                            used(CUT + timedelta(hours=1), 3000)])
        self.assertEqual(self.suspects(), [3000, 3000])

    def test_no_post_cutover_rows(self):
        self.write(self.w, [priced(days_before_cut(10), 3000)])
        self.assertEqual(self.suspects(), [])


class NoteTest(unittest.TestCase):
    def pts(self, prices_days):
        return [{"ts": ts(days_before_cut(d)), "price": p} for p, d in prices_days]

    def test_extreme_legacy_low_gets_note(self):
        points = self.pts([(10000, 40), (10000, 30), (10000, 20), (5000, 10)])
        self.assertTrue(L.needs_legacy_note(points, points[-1]))

    def test_moderate_low_has_no_note(self):
        points = self.pts([(10000, 40), (10000, 30), (10000, 20), (6100, 10)])
        self.assertFalse(L.needs_legacy_note(points, points[-1]))

    def test_post_cutover_low_has_no_note(self):
        points = self.pts([(10000, 40), (10000, 30), (10000, 20)])
        low = {"ts": ts(CUT + timedelta(days=1)), "price": 3000}
        self.assertFalse(L.needs_legacy_note(points + [low], low))

    def test_same_new_price_after_cutover_has_no_note(self):
        points = self.pts([(10000, 40), (10000, 30), (10000, 20), (5000, 10)])
        later = {"ts": ts(CUT + timedelta(days=1)), "price": 5000}
        self.assertFalse(L.needs_legacy_note(points + [later], points[-1]))

    def test_too_few_points_has_no_note(self):
        points = self.pts([(10000, 30), (3000, 10)])
        self.assertFalse(L.needs_legacy_note(points, points[-1]))


class ReadersTest(LanesMixin, unittest.TestCase):
    def setUp(self) -> None:
        super().setUp()
        self.write(self.w, wonder_rows())

    def test_product_page_stats_exclude_suspects_and_draw_them_as_no_new(self):
        data = {"product": {"asin": ASIN}}
        self.assertTrue(build_post._attach_price_history(data, self.h, self.w))
        ph = data["price_history"]
        self.assertEqual(ph["min_price"], 22000)
        self.assertNotIn(4280, [p["price"] for p in ph["points"]])
        self.assertTrue(ph["out_of_stock_now"])
        self.assertTrue(ph["spark"]["has_out_of_stock"])
        self.assertFalse(ph["legacy_condition_note"])

    def test_dashboard_history_excludes_suspects(self):
        hist = build_price_dashboard.load_merged_history(ASIN, self.watch_dir, self.h)
        prices = [p for _, p in hist]
        self.assertNotIn(4280, prices)
        self.assertIn(22724, prices)

    def test_card_chart_excludes_suspects(self):
        data = {"product": {"asin": ASIN}}
        self.assertTrue(build_post._attach_price_history(data, self.h, self.w))
        card = price_chart.card(data["price_history"])
        self.assertNotIn("4,280", json.dumps(card, ensure_ascii=False))
        self.assertEqual(card["chip"], {"kind": "oos", "text": "在庫切れ"})
        self.assertTrue(card["oos"])

    def test_where_to_buy_note_ignores_suspects(self):
        note = where_to_buy_format.build_price_history_note(
            ASIN, self.h, price_watch_root=self.w, now=CUT + timedelta(days=1))
        self.assertIsNotNone(note)
        self.assertNotIn("4,280", note)
        self.assertNotIn("4,525", note)

    def test_where_to_buy_note_does_not_carry_new_price_across_used_period(self):
        # 窓 (30 日) の始まりの時点で中古だった: 窓の前の新品 22,724 円を引き継がない
        note = where_to_buy_format.build_price_history_note(
            ASIN, self.h, price_watch_root=self.w, now=CUT + timedelta(days=15))
        self.assertTrue(note is None or "22,724" not in note, note)

    def test_product_page_note_for_unverified_extreme_low(self):
        other = "B0TESTNOTE"
        rows = [priced(days_before_cut(40 - i * 5), 10000, STOCKED) for i in range(6)]
        rows += [priced(days_before_cut(9), 4000, STOCKED), priced(days_before_cut(2), 9800, STOCKED)]
        self.write(self.w, rows, asin=other)
        data = {"product": {"asin": other}}
        self.assertTrue(build_post._attach_price_history(data, self.h, self.w))
        self.assertEqual(data["price_history"]["min_price"], 4000)
        self.assertTrue(data["price_history"]["legacy_condition_note"])


if __name__ == "__main__":
    unittest.main()
