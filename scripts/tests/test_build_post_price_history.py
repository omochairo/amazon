"""Unit tests for #2953 C案 (訂正版) — build_post の価格記録描画ゲート。

_attach_price_history はゲート (有効点 3 点以上 かつ 最古〜最新スパン 14 日以上)
を通ったときだけ ``data["price_history"]`` を添付する。ゲート未達では
``data`` を一切変更しない (テンプレの ``{% if price_history %}`` が
コンテキスト無しで何も描画しないことに依拠する)。
"""
from __future__ import annotations

import json
import pathlib
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

THIS_DIR = pathlib.Path(__file__).resolve().parent
REPO_ROOT = THIS_DIR.parent.parent  # amazon-clone/
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from build_post import _attach_price_history  # type: ignore[import-not-found]

_JST = timezone(timedelta(hours=9))


def _jst_day(ts) -> str:
    """観測時刻 (ISO・UTC) か datetime を、表示に使う日本時間の日付にする (#12283)。"""
    dt = ts if isinstance(ts, datetime) else datetime.fromisoformat(ts.replace("Z", "+00:00"))
    return dt.astimezone(_JST).strftime("%Y-%m-%d")


def _write_jsonl(root: pathlib.Path, asin: str, records: list[dict]) -> None:
    root.mkdir(parents=True, exist_ok=True)
    p = root / f"{asin.upper()}.jsonl"
    with open(p, "w", encoding="utf-8") as f:
        for rec in records:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def _rec(days_ago: int, price: int, source: str = "amazon", availability=None) -> dict:
    ts = (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat()
    return {"ts": ts, "source": source, "price": price, "availability": availability}


class GateTests(unittest.TestCase):
    def test_no_file_no_attach(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = {"product": {"asin": "B1"}}
            ok = _attach_price_history(data, pathlib.Path(tmp))
            self.assertFalse(ok)
            self.assertNotIn("price_history", data)

    def test_no_asin_no_attach(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = {"product": {}}
            ok = _attach_price_history(data, pathlib.Path(tmp))
            self.assertFalse(ok)
            self.assertNotIn("price_history", data)

    def test_too_few_points_no_attach(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            _write_jsonl(root, "B1", [_rec(20, 1000), _rec(1, 1200)])
            data = {"product": {"asin": "B1"}}
            ok = _attach_price_history(data, root)
            self.assertFalse(ok)
            self.assertNotIn("price_history", data)

    def test_span_too_short_no_attach(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            _write_jsonl(root, "B1", [_rec(5, 1000), _rec(3, 1100), _rec(1, 1200)])
            data = {"product": {"asin": "B1"}}
            ok = _attach_price_history(data, root)
            self.assertFalse(ok)
            self.assertNotIn("price_history", data)

    def test_gate_passes_and_context_correct(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            _write_jsonl(root, "B1", [
                _rec(20, 2659),
                _rec(13, 2400),  # min
                _rec(6, 2800),   # max
                _rec(0, 2700),   # latest
            ])
            data = {"product": {"asin": "B1"}}
            ok = _attach_price_history(data, root)
            self.assertTrue(ok)
            ph = data["price_history"]
            self.assertEqual(ph["min_price"], 2400)
            self.assertEqual(ph["max_price"], 2800)
            self.assertEqual(ph["latest_price"], 2700)
            self.assertGreaterEqual(ph["span_days"], 14)
            self.assertEqual(len(ph["points"]), 4)
            # points は ts 昇順 (古い→新しい)
            self.assertEqual(ph["points"][-1]["price"], 2700)
            # latest (2700) > min (2400) なので過去最安値ではない
            self.assertFalse(ph["all_time_low"])

    def test_all_time_low_true_when_latest_is_min(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            _write_jsonl(root, "B1", [
                _rec(20, 2659),
                _rec(13, 2800),  # max
                _rec(6, 2500),
                _rec(0, 2400),   # latest == min (過去最安値)
            ])
            data = {"product": {"asin": "B1"}}
            ok = _attach_price_history(data, root)
            self.assertTrue(ok)
            ph = data["price_history"]
            self.assertEqual(ph["min_price"], 2400)
            self.assertEqual(ph["latest_price"], 2400)
            self.assertTrue(ph["all_time_low"])

    def test_all_time_low_false_when_latest_above_min(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            _write_jsonl(root, "B1", [
                _rec(20, 2659),
                _rec(13, 2400),  # min (過去にもっと安い点があった)
                _rec(6, 2500),
                _rec(0, 2600),   # latest > min
            ])
            data = {"product": {"asin": "B1"}}
            ok = _attach_price_history(data, root)
            self.assertTrue(ok)
            ph = data["price_history"]
            self.assertEqual(ph["min_price"], 2400)
            self.assertEqual(ph["latest_price"], 2600)
            self.assertFalse(ph["all_time_low"])

    def test_ignores_non_amazon_source_and_invalid_price(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            _write_jsonl(root, "B1", [
                _rec(20, 2000, source="rakuten"),
                _rec(19, 0),  # invalid price, ignored
                _rec(18, 2000),
                _rec(10, 2100),
                _rec(1, 2200),
            ])
            data = {"product": {"asin": "B1"}}
            ok = _attach_price_history(data, root)
            self.assertTrue(ok)
            # only 3 valid amazon points (18, 10, 1 days ago)
            self.assertEqual(len(data["price_history"]["points"]), 3)

    def test_chart_window_equals_full_history(self):
        """#5120: 直近12点への切り詰めを撤廃。グラフの窓 = 文章の窓 (全履歴)。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            recs = [_rec(30 - i, 1000 + i * 10) for i in range(20)]
            _write_jsonl(root, "B1", recs)
            data = {"product": {"asin": "B1"}}
            ok = _attach_price_history(data, root)
            self.assertTrue(ok)
            ph = data["price_history"]
            self.assertEqual(len(ph["points"]), 20)
            self.assertEqual(ph["points"][-1]["price"], recs[-1]["price"])
            # spark のセグメントに含まれる頂点数も全20点ぶんの経路を覆う
            # (step-after で各観測につき水平+垂直の2頂点を追加するので、
            # 単純な点数一致ではなく「最初と最後の座標が全区間を覆う」ことを見る)
            all_points_str = " ".join(seg["points"] for seg in ph["spark"]["segments"])
            coords = [tuple(map(float, xy.split(","))) for xy in all_points_str.split(" ")]
            xs = [c[0] for c in coords]
            # #5120 追補: プロット領域は x=52〜296 (左52pxはy軸ラベル用の余白)
            self.assertAlmostEqual(min(xs), 52.0, places=1)
            self.assertAlmostEqual(max(xs), 296.0, places=1)

    def test_corrupted_lines_are_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            root.mkdir(parents=True, exist_ok=True)
            p = root / "B1.jsonl"
            lines = [
                "not-json",
                json.dumps(_rec(20, 1000)),
                json.dumps(_rec(13, 1100)),
                json.dumps(_rec(1, 1200)),
            ]
            p.write_text("\n".join(lines) + "\n", encoding="utf-8")
            data = {"product": {"asin": "B1"}}
            ok = _attach_price_history(data, root)
            self.assertTrue(ok)
            self.assertEqual(len(data["price_history"]["points"]), 3)


class TwoLaneMergeTests(unittest.TestCase):
    """週次 (price_history) と日次 (price_watch) をマージして読む。

    2 レーンは dedupe が独立に効いて位相がずれ、実測でほぼ相補だった。片方だけを
    読むと min_price を高く見積もり、all_time_low を誤って True にしていた
    (実データ replay で 138 記事の min_price が下がり、120 記事で all_time_low
    の真偽が反転)。
    """

    def test_watch_lane_lowers_min_price(self):
        with tempfile.TemporaryDirectory() as tmp:
            hist = pathlib.Path(tmp) / "price_history"
            watch = pathlib.Path(tmp) / "price_watch"
            _write_jsonl(hist, "B1", [_rec(20, 2000), _rec(12, 1900), _rec(2, 1800)])
            _write_jsonl(watch, "B1", [_rec(15, 1500), _rec(6, 1700)])
            data = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(data, hist, watch))
            self.assertEqual(data["price_history"]["min_price"], 1500)

    def test_watch_lane_falsifies_all_time_low(self):
        """週次だけ見ると「最新が過去最安」に見えるが、日次にもっと安い点がある。"""
        with tempfile.TemporaryDirectory() as tmp:
            hist = pathlib.Path(tmp) / "price_history"
            watch = pathlib.Path(tmp) / "price_watch"
            _write_jsonl(hist, "B1", [_rec(20, 2000), _rec(12, 1900), _rec(2, 1800)])
            only_hist = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(only_hist, hist))
            self.assertTrue(only_hist["price_history"]["all_time_low"])

            _write_jsonl(watch, "B1", [_rec(9, 1600)])
            merged = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(merged, hist, watch))
            self.assertFalse(merged["price_history"]["all_time_low"])

    def test_gate_passes_only_after_merge(self):
        """各レーン単独ではスパン 14 日に届かないが、合算すれば届く。"""
        with tempfile.TemporaryDirectory() as tmp:
            hist = pathlib.Path(tmp) / "price_history"
            watch = pathlib.Path(tmp) / "price_watch"
            _write_jsonl(hist, "B1", [_rec(20, 2000), _rec(18, 1950)])
            _write_jsonl(watch, "B1", [_rec(2, 1800)])
            self.assertFalse(_attach_price_history({"product": {"asin": "B1"}}, hist))
            data = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(data, hist, watch))
            self.assertGreaterEqual(data["price_history"]["span_days"], 14)

    def test_identical_points_deduped_across_lanes(self):
        """両レーンに同一 (ts, price) があっても点数を水増ししない。"""
        with tempfile.TemporaryDirectory() as tmp:
            hist = pathlib.Path(tmp) / "price_history"
            watch = pathlib.Path(tmp) / "price_watch"
            recs = [_rec(20, 2000), _rec(12, 1900), _rec(2, 1800)]
            _write_jsonl(hist, "B1", recs)
            _write_jsonl(watch, "B1", recs)
            data = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(data, hist, watch))
            self.assertEqual(len(data["price_history"]["points"]), 3)

    def test_missing_watch_dir_is_backward_compatible(self):
        with tempfile.TemporaryDirectory() as tmp:
            hist = pathlib.Path(tmp) / "price_history"
            watch = pathlib.Path(tmp) / "price_watch"  # 作らない
            _write_jsonl(hist, "B1", [_rec(20, 2000), _rec(12, 1900), _rec(2, 1800)])
            data = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(data, hist, watch))
            self.assertEqual(data["price_history"]["min_price"], 1800)


class SparkGeometryTests(unittest.TestCase):
    """#5120: x を経過時間に比例させ、階段線 + 未観測ギャップの破線分割を検証する。"""

    def test_x_is_time_proportional_not_equally_spaced(self):
        # 0日, 20日, 40日 (span=40日) の3点。中点が 1/2 でなく "1/4" 相当の
        # 位置に来るよう、間隔を極端に不揃いにする: 0日, 30日, 40日 (span=40日)。
        # プロット領域は x=52〜296 (幅244)。30日時点は 30/40 = 0.75 ->
        # x = 52 + 0.75*244 = 235.0。等間隔レイアウトなら中点の index は
        # 1/2 -> x = 52 + 0.5*244 = 174.0 になるはずなので、235.0 ではなく
        # 174.0 に近ければ現行の等間隔バグ、235.0 に近ければ正しい。
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            _write_jsonl(root, "B1", [_rec(40, 1000), _rec(10, 1100), _rec(0, 1200)])
            data = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(data, root))
            segs = data["price_history"]["spark"]["segments"]
            all_xy = " ".join(s["points"] for s in segs).split(" ")
            xs = [float(p.split(",")[0]) for p in all_xy]
            # 等間隔 (174.0) には無く、時間比例 (235.0 近傍) の x が現れる
            self.assertTrue(any(abs(x - 235.0) < 1.0 for x in xs), xs)
            self.assertFalse(any(abs(x - 174.0) < 1.0 for x in xs), xs)

    def test_quarter_span_point_lands_near_expected_x(self):
        # 4点を 0, 10, 30, 40日前に配置 (span=40日)。10日前の点は
        # 経過時間 30/40 = 0.75 -> x = 52 + 0.75*244 = 235.0 に来るはず
        # (等間隔なら index 2/3 -> x ≈ 214.7 になる)。
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            _write_jsonl(root, "B1", [_rec(40, 1000), _rec(30, 1050), _rec(10, 1100), _rec(0, 1200)])
            data = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(data, root))
            segs = data["price_history"]["spark"]["segments"]
            all_xy = " ".join(s["points"] for s in segs).split(" ")
            xs = sorted(set(float(p.split(",")[0]) for p in all_xy))
            self.assertTrue(any(abs(x - 235.0) < 1.0 for x in xs), xs)

    def test_all_equal_prices_give_y_mid_and_no_crash(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            _write_jsonl(root, "B1", [_rec(20, 1500), _rec(10, 1500), _rec(0, 1500)])
            data = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(data, root))
            segs = data["price_history"]["spark"]["segments"]
            all_xy = " ".join(s["points"] for s in segs).split(" ")
            ys = [float(p.split(",")[1]) for p in all_xy]
            # プロット領域 y=8〜56 の中点は 32.0
            self.assertTrue(all(y == 32.0 for y in ys), ys)

    def test_long_gap_produces_unobserved_segment(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            # 0-5日: 密な観測。5日->25日: 20日ギャップ (>14日, 未観測)。
            _write_jsonl(root, "B1", [
                _rec(25, 1000), _rec(20, 1050),
                _rec(5, 1100), _rec(0, 1200),
            ])
            data = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(data, root))
            segs = data["price_history"]["spark"]["segments"]
            observed_flags = [s["observed"] for s in segs]
            self.assertIn(False, observed_flags)
            self.assertIn(True, observed_flags)

    def test_normal_interval_stays_observed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            _write_jsonl(root, "B1", [_rec(20, 1000), _rec(14, 1050), _rec(7, 1100), _rec(0, 1200)])
            data = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(data, root))
            segs = data["price_history"]["spark"]["segments"]
            self.assertTrue(all(s["observed"] for s in segs))
            self.assertEqual(len(segs), 1)

    def test_step_after_vertex_exists_before_price_change(self):
        # step-after: 価格が変わる直前に、同じ y (直前の価格) を保ったまま
        # 新しい x まで水平移動する頂点が入る。
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            _write_jsonl(root, "B1", [_rec(20, 1000), _rec(10, 1000), _rec(0, 2000)])
            data = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(data, root))
            segs = data["price_history"]["spark"]["segments"]
            all_xy = " ".join(s["points"] for s in segs).split(" ")
            coords = [tuple(map(float, p.split(","))) for p in all_xy]
            # 最後の観測点 (最新, price=2000 -> y=8.0) の x と同じ x に、
            # 直前の価格 (1000 -> y=56.0) を保持した頂点があるはず
            last_x = coords[-1][0]
            self.assertTrue(
                any(abs(x - last_x) < 0.01 and abs(y - 56.0) < 0.01 for x, y in coords[:-1]),
                coords,
            )


    def test_gap_vertical_move_is_observed_not_dashed(self):
        """#5120 追補: ギャップ辺の垂直移動 (新観測時点の実測変化) は破線に
        含めない。破線は「水平の未観測ホールド」だけを覆うべき。
        """
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            # 0-5日: 密な観測。5日->25日: 20日ギャップ (>14日)。ギャップの
            # 終端 (25日前=最古側) で価格が 1100 -> 1000 に実測変化する。
            _write_jsonl(root, "B1", [
                _rec(25, 1000), _rec(20, 1100),
                _rec(5, 1200), _rec(0, 1300),
            ])
            data = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(data, root))
            segs = data["price_history"]["spark"]["segments"]
            dashed = [s for s in segs if not s["observed"]]
            observed = [s for s in segs if s["observed"]]
            self.assertEqual(len(dashed), 1)
            dashed_coords = [tuple(map(float, p.split(","))) for p in dashed[0]["points"].split(" ")]
            # 破線セグメントは水平ホールドのみ = 全頂点の y が同一
            ys = {y for _, y in dashed_coords}
            self.assertEqual(len(ys), 1, dashed_coords)
            # 破線の終端 x と、いずれかの観測(実線)セグメントの先頭 x が
            # 一致する (垂直移動がそこから観測済みとして続く)
            dashed_end_x = dashed_coords[-1][0]
            observed_start_xs = [tuple(map(float, s["points"].split(" ")[0].split(",")))[0] for s in observed]
            self.assertIn(dashed_end_x, observed_start_xs)
            # 垂直移動 (y が変わる辺) が観測セグモートのどこかに存在する
            all_observed_coords = []
            for s in observed:
                all_observed_coords.append([tuple(map(float, p.split(","))) for p in s["points"].split(" ")])
            found_vertical_at_dashed_end = False
            for coords_list in all_observed_coords:
                for i in range(len(coords_list) - 1):
                    if coords_list[i][0] == dashed_end_x and coords_list[i][1] != coords_list[i + 1][1] \
                            and coords_list[i + 1][0] == dashed_end_x:
                        found_vertical_at_dashed_end = True
            self.assertTrue(found_vertical_at_dashed_end, all_observed_coords)

    def test_no_consecutive_duplicate_coords_in_any_segment(self):
        """#5120 追補: 価格が変わらない辺で step 頂点=実観測点となり、丸め後
        座標が直前と同一になる場合は追加しない (無駄なマークアップ削減)。
        """
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            recs = [_rec(30 - i, 1000 if i % 3 else 1000 + i) for i in range(15)]
            _write_jsonl(root, "B1", recs)
            data = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(data, root))
            segs = data["price_history"]["spark"]["segments"]
            for seg in segs:
                coords = [tuple(map(float, p.split(","))) for p in seg["points"].split(" ")]
                for i in range(len(coords) - 1):
                    self.assertNotEqual(coords[i], coords[i + 1], (seg, coords))
                # セグメントは最低2頂点 (単一頂点の polyline は出力しない)
                self.assertGreaterEqual(len(coords), 2)

    def test_y_labels_have_yen_formatted_max_and_min(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            _write_jsonl(root, "B1", [_rec(20, 1680), _rec(10, 2000), _rec(0, 1900)])
            data = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(data, root))
            y_labels = data["price_history"]["spark"]["y_labels"]
            self.assertEqual(len(y_labels), 2)
            texts = {label["text"] for label in y_labels}
            self.assertEqual(texts, {"¥1,680", "¥2,000"})
            for label in y_labels:
                self.assertEqual(label["anchor"], "end")
                self.assertEqual(label["x"], 48.0)

    def test_y_label_single_when_all_prices_equal(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            _write_jsonl(root, "B1", [_rec(20, 1500), _rec(10, 1500), _rec(0, 1500)])
            data = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(data, root))
            y_labels = data["price_history"]["spark"]["y_labels"]
            self.assertEqual(len(y_labels), 1)
            self.assertEqual(y_labels[0]["text"], "¥1,500")

    def test_x_labels_are_oldest_and_newest_dates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            recs = [_rec(20, 1000), _rec(10, 1100), _rec(0, 1200)]
            _write_jsonl(root, "B1", recs)
            data = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(data, root))
            x_labels = data["price_history"]["spark"]["x_labels"]
            self.assertEqual(len(x_labels), 2)
            self.assertEqual(x_labels[0]["text"], _jst_day(recs[0]["ts"]))
            self.assertEqual(x_labels[0]["anchor"], "start")
            self.assertEqual(x_labels[1]["text"], _jst_day(recs[-1]["ts"]))
            self.assertEqual(x_labels[1]["anchor"], "end")

    def test_dots_match_observed_points_not_step_vertices(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            # 価格が横ばい→ジャンプ: step-after で水平保持の中間頂点が入るが、
            # dots は実観測点 (3点) だけを持つべき。
            _write_jsonl(root, "B1", [_rec(20, 1000), _rec(10, 1000), _rec(0, 2000)])
            data = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(data, root))
            dots = data["price_history"]["spark"]["dots"]
            self.assertEqual(len(dots), 3)

    def test_legend_absent_without_gap(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            _write_jsonl(root, "B1", [_rec(20, 1000), _rec(14, 1050), _rec(7, 1100), _rec(0, 1200)])
            data = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(data, root))
            self.assertIsNone(data["price_history"]["spark"]["legend"])

    def test_legend_present_with_gap(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            _write_jsonl(root, "B1", [_rec(25, 1000), _rec(20, 1050), _rec(5, 1100), _rec(0, 1200)])
            data = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(data, root))
            legend = data["price_history"]["spark"]["legend"]
            self.assertIsNotNone(legend)
            self.assertEqual(legend["text"], "破線＝未観測期間")


def _write_latest_json(path: pathlib.Path, items: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"generated_at": "2026-08-13T00:00:00+00:00", "items": items,
                     "source": "creators-api", "stats": {}}, ensure_ascii=False),
        encoding="utf-8",
    )


class CheckedDailyTests(unittest.TestCase):
    """#5120 追補: latest.json (日次レーンの最新スナップショット) を読んで
    「今日も見た」かどうかを ``checked_daily`` / ``last_checked_date`` に
    反映する。latest.json 側の異常はすべて従来の週次表記へ静かにフォールバック
    する (例外で落とさない)。
    """

    def test_missing_latest_json_falls_back_to_weekly(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "price_history"
            latest = pathlib.Path(tmp) / "price_watch" / "latest.json"  # 作らない
            _write_jsonl(root, "B1", [_rec(20, 1000), _rec(10, 1100), _rec(0, 1200)])
            data = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(data, root, price_watch_latest_path=latest))
            self.assertFalse(data["price_history"]["checked_daily"])
            self.assertIsNone(data["price_history"]["last_checked_date"])

    def test_asin_present_in_latest_json_sets_checked_daily_true(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "price_history"
            latest = pathlib.Path(tmp) / "price_watch" / "latest.json"
            _write_jsonl(root, "B1", [_rec(20, 1000), _rec(10, 1100), _rec(0, 1200)])
            _write_latest_json(latest, {"B1": {"p": 1200, "ts": "2026-08-13T01:00:00+00:00"}})
            data = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(data, root, price_watch_latest_path=latest))
            self.assertTrue(data["price_history"]["checked_daily"])
            self.assertEqual(data["price_history"]["last_checked_date"], "2026-08-13")

    def test_asin_missing_from_latest_json_items_falls_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "price_history"
            latest = pathlib.Path(tmp) / "price_watch" / "latest.json"
            _write_jsonl(root, "B1", [_rec(20, 1000), _rec(10, 1100), _rec(0, 1200)])
            _write_latest_json(latest, {"OTHERASIN": {"p": 500, "ts": "2026-08-13T01:00:00+00:00"}})
            data = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(data, root, price_watch_latest_path=latest))
            self.assertFalse(data["price_history"]["checked_daily"])
            self.assertIsNone(data["price_history"]["last_checked_date"])

    def test_corrupted_latest_json_falls_back_without_raising(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "price_history"
            latest = pathlib.Path(tmp) / "price_watch" / "latest.json"
            _write_jsonl(root, "B1", [_rec(20, 1000), _rec(10, 1100), _rec(0, 1200)])
            latest.parent.mkdir(parents=True, exist_ok=True)
            latest.write_text("{not valid json", encoding="utf-8")
            data = {"product": {"asin": "B1"}}
            # 例外を投げず False にフォールバックすること自体がテスト対象
            self.assertTrue(_attach_price_history(data, root, price_watch_latest_path=latest))
            self.assertFalse(data["price_history"]["checked_daily"])
            self.assertIsNone(data["price_history"]["last_checked_date"])

    def test_no_latest_path_given_defaults_to_weekly(self):
        """後方互換: price_watch_latest_path 省略時は checked_daily=False。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "price_history"
            _write_jsonl(root, "B1", [_rec(20, 1000), _rec(10, 1100), _rec(0, 1200)])
            data = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(data, root))
            self.assertFalse(data["price_history"]["checked_daily"])
            self.assertIsNone(data["price_history"]["last_checked_date"])


class ChangeCountTests(unittest.TestCase):
    """#5120 追補: change_count = 隣接する記録間で価格が変わった回数。

    「N回計測しました」ではなく「N回の値動きをとらえました」という、記録から
    厳密に言える主張だけを支える数値。records (jsonl の行数) とは別物。
    """

    def test_change_count_matches_number_of_price_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            # 1000 -> 1000 (変化なし) -> 1200 (変化) -> 1200 (変化なし) -> 1300 (変化)
            _write_jsonl(root, "B1", [
                _rec(20, 1000), _rec(15, 1000), _rec(10, 1200), _rec(5, 1200), _rec(0, 1300),
            ])
            data = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(data, root))
            self.assertEqual(data["price_history"]["change_count"], 2)

    def test_change_count_zero_when_all_prices_equal(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            _write_jsonl(root, "B1", [_rec(20, 1500), _rec(10, 1500), _rec(0, 1500)])
            data = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(data, root))
            self.assertEqual(data["price_history"]["change_count"], 0)

    def test_change_count_records_records_not_records_count(self):
        """records (jsonl 行数) が多くても change_count はそれと独立に数える。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            # 5レコードだが価格変化は1回だけ
            _write_jsonl(root, "B1", [
                _rec(20, 1000), _rec(16, 1000), _rec(12, 1000), _rec(6, 1000), _rec(0, 1100),
            ])
            data = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(data, root))
            ph = data["price_history"]
            self.assertEqual(len(ph["points"]), 5)
            self.assertEqual(ph["change_count"], 1)
            self.assertNotEqual(ph["change_count"], len(ph["points"]))


class TableRowDedupeTests(unittest.TestCase):
    """#5120 追補: 週次/日次2レーンが同じ日に同じ価格を別時刻で記録すると、
    日付単位に丸めて出す表には完全に同じ行が2つ並ぶ (読者にはバグに見える)。
    表だけ間引き、SVG の座標・ドット・生の points は一切変更しない。
    """

    def test_duplicate_date_price_rows_are_deduped_in_table_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            recs = [
                _rec(20, 1000),
                _rec(10, 1200),
                _rec(10, 1200),  # 同日・同価格 (別レーンの重複を模す)
                _rec(0, 1300),
            ]
            _write_jsonl(root, "B1", recs)
            data = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(data, root))
            ph = data["price_history"]
            self.assertEqual(len(ph["points"]), 4)  # 生の points は間引かない
            self.assertEqual(len(ph["table_rows"]), 3)  # table だけ間引く
            self.assertEqual(len(ph["spark"]["dots"]), 4)  # SVG のドットも間引かない

    def test_same_date_different_price_rows_are_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            recs = [_rec(20, 1000), _rec(10, 1680), _rec(10, 1980), _rec(0, 1980)]
            _write_jsonl(root, "B1", recs)
            data = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(data, root))
            ph = data["price_history"]
            # 10日前の2行 (1680 -> 1980) は同日でも価格が違うので両方残る
            self.assertEqual(len(ph["table_rows"]), 4)


class GraphExtensionTests(unittest.TestCase):
    """#5120 追補2: 「最終確認日まで価格が変わっていない」ことが latest.json
    で確定しているときだけ、階段線を最終確認日まで水平に延長する。
    """

    def _future_ts(self, days: int = 2) -> str:
        return (datetime.now(timezone.utc) + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S+00:00")

    def test_extends_when_daily_and_price_matches(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "price_history"
            latest = pathlib.Path(tmp) / "price_watch" / "latest.json"
            recs = [_rec(20, 1000), _rec(10, 1200), _rec(0, 1500)]
            _write_jsonl(root, "B1", recs)
            future_ts = self._future_ts()
            _write_latest_json(latest, {"B1": {"p": 1500, "ts": future_ts}})
            data = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(data, root, price_watch_latest_path=latest))
            spark = data["price_history"]["spark"]
            self.assertEqual(spark["x_labels"][-1]["text"], _jst_day(future_ts))
            all_xy = " ".join(s["points"] for s in spark["segments"]).split(" ")
            xs = [float(p.split(",")[0]) for p in all_xy]
            self.assertAlmostEqual(max(xs), 296.0, places=1)

    def test_no_extension_when_watch_price_is_null(self):
        """latest.json に p が無い (在庫切れ等、#5130 で別途起票済み) は延長しない。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "price_history"
            latest = pathlib.Path(tmp) / "price_watch" / "latest.json"
            recs = [_rec(20, 1000), _rec(10, 1200), _rec(0, 1500)]
            _write_jsonl(root, "B1", recs)
            future_ts = self._future_ts()
            _write_latest_json(latest, {"B1": {"ts": future_ts}})  # p 無し
            data = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(data, root, price_watch_latest_path=latest))
            spark = data["price_history"]["spark"]
            self.assertEqual(spark["x_labels"][-1]["text"], _jst_day(recs[-1]["ts"]))

    def test_no_extension_when_watch_price_mismatches_last_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "price_history"
            latest = pathlib.Path(tmp) / "price_watch" / "latest.json"
            recs = [_rec(20, 1000), _rec(10, 1200), _rec(0, 1500)]
            _write_jsonl(root, "B1", recs)
            future_ts = self._future_ts()
            _write_latest_json(latest, {"B1": {"p": 1600, "ts": future_ts}})  # 価格不一致
            data = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(data, root, price_watch_latest_path=latest))
            spark = data["price_history"]["spark"]
            self.assertEqual(spark["x_labels"][-1]["text"], _jst_day(recs[-1]["ts"]))

    def test_price_on_the_card_becomes_the_last_point(self):
        # 週次が 1,500 を書いた後に日次が 1,600 を見たが、日次は前の記録も 1,600 なので書かなかった
        def attach(root, **card):
            data = {"product": {"asin": "B1", "prices": {"amazon": {
                "price": 1600, "price_observed_at": self._future_ts(), "availability": "在庫あり。", **card}}}}
            self.assertTrue(_attach_price_history(data, root))
            return data["price_history"]
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "price_history"
            _write_jsonl(root, "B1", [_rec(20, 1000), _rec(10, 1600), _rec(0, 1500)])
            ph = attach(root)
            self.assertEqual((ph["latest_price"], len(ph["points"])), (1600, 4))
            # 記録より古い観測・同じ値段・在庫切れ・値段なしでは足さない
            for card in ({"price_observed_at": "2020-01-01T00:00:00+00:00"}, {"price": 1500},
                         {"availability": "現在在庫切れです。"}, {"price": 0}, {"price_observed_at": None}):
                with self.subTest(card=card):
                    self.assertEqual(attach(root, **card)["latest_price"], 1500)

    def test_no_extension_when_not_checked_daily(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "price_history"
            recs = [_rec(20, 1000), _rec(10, 1200), _rec(0, 1500)]
            _write_jsonl(root, "B1", recs)
            data = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(data, root))  # latest_path 省略
            spark = data["price_history"]["spark"]
            self.assertEqual(spark["x_labels"][-1]["text"], _jst_day(recs[-1]["ts"]))

    def test_no_extension_when_last_checked_date_not_after_last_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "price_history"
            latest = pathlib.Path(tmp) / "price_watch" / "latest.json"
            recs = [_rec(20, 1000), _rec(10, 1200), _rec(0, 1500)]
            _write_jsonl(root, "B1", recs)
            _write_latest_json(latest, {"B1": {"p": 1500, "ts": recs[-1]["ts"]}})  # 最終記録と同日
            data = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(data, root, price_watch_latest_path=latest))
            spark = data["price_history"]["spark"]
            self.assertEqual(spark["x_labels"][-1]["text"], _jst_day(recs[-1]["ts"]))

    def test_extension_adds_no_dots_or_table_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "price_history"
            latest = pathlib.Path(tmp) / "price_watch" / "latest.json"
            recs = [_rec(20, 1000), _rec(10, 1200), _rec(0, 1500)]
            _write_jsonl(root, "B1", recs)
            future_ts = self._future_ts()
            _write_latest_json(latest, {"B1": {"p": 1500, "ts": future_ts}})
            data = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(data, root, price_watch_latest_path=latest))
            ph = data["price_history"]
            self.assertEqual(len(ph["spark"]["dots"]), 3)  # 観測点3件のまま (延長分は追加しない)
            self.assertEqual(len(ph["table_rows"]), 3)  # 表にも行を足さない


class SpanDaysExtensionTests(unittest.TestCase):
    """#5120 追補3: 延長が適用されたページでは表示用 span_days を延長後の
    終端 (x軸右端ラベル) と一致させる。ただし描画ゲート
    (_PRICE_HISTORY_MIN_SPAN_DAYS) は記録ベースのスパンから絶対に動かさない
    (延長によるゲート回避を防ぐ)。
    """

    def _future_ts(self, days: int) -> str:
        return (datetime.now(timezone.utc) + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S+00:00")

    def test_span_days_matches_x_axis_when_extended(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "price_history"
            latest = pathlib.Path(tmp) / "price_watch" / "latest.json"
            recs = [_rec(20, 1000), _rec(10, 1200), _rec(0, 1500)]
            _write_jsonl(root, "B1", recs)
            future_ts = self._future_ts(5)
            _write_latest_json(latest, {"B1": {"p": 1500, "ts": future_ts}})
            data = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(data, root, price_watch_latest_path=latest))
            ph = data["price_history"]

            oldest_dt = datetime.fromisoformat(recs[0]["ts"])
            # span_days は日付どうしの引き算 (x_labels の calendar date 文字列と
            # 機械的に一致させるため、時刻を持つ .days floor は使わない)。
            end_date = datetime.fromisoformat(_jst_day(future_ts)).date()
            expected_span = (end_date - oldest_dt.astimezone(_JST).date()).days
            self.assertEqual(ph["span_days"], expected_span)
            # 記録ベースのスパン (20日) とは異なる = ちゃんと延長後の値になっている
            self.assertNotEqual(ph["span_days"], 20)
            # x軸ラベルの開始/終了日と本文の日数が一致する
            x_labels = ph["spark"]["x_labels"]
            label_start = datetime.fromisoformat(x_labels[0]["text"] + "T00:00:00+00:00")
            label_end = datetime.fromisoformat(x_labels[-1]["text"] + "T00:00:00+00:00")
            self.assertEqual((label_end - label_start).days, ph["span_days"])

    def test_span_days_matches_calendar_diff_when_not_extended(self):
        """#5120 追補4: 延長しないページでも span_days は x_labels と同じ
        カレンダー日付どうしの差にする (timestamp の floor は使わない)。
        """
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "price_history"
            recs = [_rec(20, 1000), _rec(10, 1200), _rec(0, 1500)]
            _write_jsonl(root, "B1", recs)
            data = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(data, root))  # 延長なし (latest_path 省略)
            ph = data["price_history"]
            oldest_dt = datetime.fromisoformat(recs[0]["ts"])
            newest_dt = datetime.fromisoformat(recs[-1]["ts"])
            self.assertEqual(ph["span_days"],
                             (newest_dt.astimezone(_JST).date() - oldest_dt.astimezone(_JST).date()).days)

    def test_span_days_matches_calendar_diff_at_time_of_day_boundary(self):
        """#5120 追補4 の回帰テスト: 実データで 188/503 件が該当した「最古の
        観測が正午より後の時刻」の境界ケースを時刻を作り込んで固定する。

        最古 07-01 20:00, 最新 07-20 02:00 は exact な経過時間では
        18日6時間 (floor で18日) だが、カレンダー日付の差 (07-20 - 07-01)
        は19日。#5120 修正前はここが 18 と 19 でずれていた (文章とグラフの
        窓が一致しない)。
        """
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "price_history"
            recs = [
                # 日本時間で 07-01 20:00 / 07-10 12:00 / 07-20 02:00 (#12283 で x 軸を日本時間にした)
                {"ts": "2026-07-01T11:00:00+00:00", "source": "amazon", "price": 1000, "availability": None},
                {"ts": "2026-07-10T03:00:00+00:00", "source": "amazon", "price": 1100, "availability": None},
                {"ts": "2026-07-19T17:00:00+00:00", "source": "amazon", "price": 1200, "availability": None},
            ]
            _write_jsonl(root, "B1", recs)
            data = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(data, root))
            ph = data["price_history"]
            # timestamp floor なら 18 になってしまう箇所が、カレンダー日付
            # どうしの差である 19 になっていること。
            self.assertEqual(ph["span_days"], 19)
            self.assertNotEqual(ph["span_days"], 18)
            # x_labels の日数差とも一致する
            x_labels = ph["spark"]["x_labels"]
            label_start = datetime.fromisoformat(x_labels[0]["text"] + "T00:00:00+00:00")
            label_end = datetime.fromisoformat(x_labels[-1]["text"] + "T00:00:00+00:00")
            self.assertEqual((label_end - label_start).days, ph["span_days"])

    def test_span_days_matches_x_axis_when_extended_time_of_day_boundary(self):
        """延長ありでも同じ境界ケース (最古の時刻が正午より後) で一致すること。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "price_history"
            latest = pathlib.Path(tmp) / "price_watch" / "latest.json"
            recs = [
                # 日本時間で 07-01 20:00 / 07-10 12:00 / 07-20 02:00 (#12283 で x 軸を日本時間にした)
                {"ts": "2026-07-01T11:00:00+00:00", "source": "amazon", "price": 1000, "availability": None},
                {"ts": "2026-07-10T03:00:00+00:00", "source": "amazon", "price": 1100, "availability": None},
                {"ts": "2026-07-19T17:00:00+00:00", "source": "amazon", "price": 1200, "availability": None},
            ]
            _write_jsonl(root, "B1", recs)
            _write_latest_json(latest, {"B1": {"p": 1200, "ts": "2026-08-05T09:00:00+00:00"}})
            data = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(data, root, price_watch_latest_path=latest))
            ph = data["price_history"]
            x_labels = ph["spark"]["x_labels"]
            self.assertEqual(x_labels[-1]["text"], "2026-08-05")
            label_start = datetime.fromisoformat(x_labels[0]["text"] + "T00:00:00+00:00")
            label_end = datetime.fromisoformat(x_labels[-1]["text"] + "T00:00:00+00:00")
            self.assertEqual((label_end - label_start).days, ph["span_days"])

    def test_gate_not_bypassed_by_extension(self):
        """記録ベースのスパンが14日未満のページは、延長対象になり得ても
        (=latest.json 上は先の日付・同一価格) ゲートを通過してはいけない。
        """
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "price_history"
            latest = pathlib.Path(tmp) / "price_watch" / "latest.json"
            # 記録ベースのスパンは 8日 (<14) — 延長を考慮しなければゲート未達
            recs = [_rec(8, 1000), _rec(4, 1000), _rec(0, 1000)]
            _write_jsonl(root, "B1", recs)
            # 30日先まで同一価格が続くという latest.json (延長条件は満たす)
            future_ts = self._future_ts(30)
            _write_latest_json(latest, {"B1": {"p": 1000, "ts": future_ts}})
            data = {"product": {"asin": "B1"}}
            ok = _attach_price_history(data, root, price_watch_latest_path=latest)
            self.assertFalse(ok)
            self.assertNotIn("price_history", data)

    def test_gate_still_uses_timestamp_span_not_calendar_span(self):
        """#5120 追補4 の回帰テスト: 表示用 span_days をカレンダー日付ベースに
        統一しても、ゲート判定 (gate_span_days) は timestamp ベースの floor
        のまま。カレンダー日付差では14日ちょうどだが exact な経過時間では
        14日未満、という境界を作ってゲートが落ちることを確認する
        (=ゲートが誤ってカレンダーベースの値を使っていない証拠)。
        """
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "price_history"
            # カレンダー日付差 (日本時間): 07-15 - 07-01 = 14日。
            # exact な経過時間: 日本時間 07-01 20:00 -> 07-15 10:00 = 13日14時間 (floor=13)。
            # 表示の日付は日本時間なので、境界も日本時間で作る (#12283)。
            recs = [
                {"ts": "2026-07-01T11:00:00+00:00", "source": "amazon", "price": 1000, "availability": None},
                {"ts": "2026-07-08T03:00:00+00:00", "source": "amazon", "price": 1100, "availability": None},
                {"ts": "2026-07-15T01:00:00+00:00", "source": "amazon", "price": 1200, "availability": None},
            ]
            _write_jsonl(root, "B1", recs)
            data = {"product": {"asin": "B1"}}
            ok = _attach_price_history(data, root)
            self.assertFalse(ok)
            self.assertNotIn("price_history", data)



class JstDateTests(unittest.TestCase):
    """価格推移の日付は日本時間 (#12283)。UTC 15 時以降の観測は日本時間では翌日になる。"""

    def test_table_and_min_date_use_jst(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            _write_jsonl(root, "B1", [
                {"ts": "2026-07-01T20:23:00+00:00", "source": "amazon", "price": 900, "availability": None},
                {"ts": "2026-07-10T05:00:00+00:00", "source": "amazon", "price": 1100, "availability": None},
                {"ts": "2026-07-20T20:23:00+00:00", "source": "amazon", "price": 1200, "availability": None},
            ])
            data = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(data, root))
            ph = data["price_history"]
            self.assertEqual([r["date"] for r in ph["table_rows"]], ["2026-07-02", "2026-07-10", "2026-07-21"])
            self.assertEqual(ph["min_price_date"], "2026-07-02")
            self.assertEqual([lb["text"] for lb in ph["spark"]["x_labels"]], ["2026-07-02", "2026-07-21"])
            self.assertEqual(ph["span_days"], 19)

    def test_no_extension_when_last_check_is_same_jst_day(self):
        # 最後の記録 UTC 07-20 20:23 (日本時間 07-21 05:23) と最終確認 UTC 07-21 01:00
        # (日本時間 07-21 10:00) は日本時間では同じ日なので、グラフを伸ばさない
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "price_history"
            latest = pathlib.Path(tmp) / "price_watch" / "latest.json"
            _write_jsonl(root, "B1", [
                {"ts": "2026-07-01T20:23:00+00:00", "source": "amazon", "price": 900, "availability": None},
                {"ts": "2026-07-10T05:00:00+00:00", "source": "amazon", "price": 1100, "availability": None},
                {"ts": "2026-07-20T20:23:00+00:00", "source": "amazon", "price": 1200, "availability": None},
            ])
            _write_latest_json(latest, {"B1": {"p": 1200, "ts": "2026-07-21T01:00:00+00:00"}})
            data = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(data, root, price_watch_latest_path=latest))
            ph = data["price_history"]
            self.assertEqual(ph["last_checked_date"], "2026-07-21")
            self.assertEqual(ph["spark"]["x_labels"][-1]["text"], "2026-07-21")
            self.assertEqual(ph["span_days"], 19)

    def test_naive_timestamps_are_utc(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            _write_jsonl(root, "B1", [
                {"ts": "2026-07-01T20:23:00", "source": "amazon", "price": 900, "availability": None},
                {"ts": "2026-07-10T05:00:00", "source": "amazon", "price": 1100, "availability": None},
                {"ts": "2026-07-20T20:23:00", "source": "amazon", "price": 1200, "availability": None},
            ])
            data = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(data, root))
            ph = data["price_history"]
            self.assertEqual(ph["min_price_date"], "2026-07-02")
            self.assertEqual([lb["text"] for lb in ph["spark"]["x_labels"]], ["2026-07-02", "2026-07-21"])


if __name__ == "__main__":
    unittest.main()


def _oos_rec(days_ago: int, message: str = "現在在庫切れです。", source: str = "amazon") -> dict:
    """#5130 項目1 で jsonl に残るようになった在庫切れ観測 (price=None)。"""
    ts = (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat()
    return {"ts": ts, "source": source, "price": None, "availability": message}


class OutOfStockContextTests(unittest.TestCase):
    """#5130 項目2/3: 在庫切れ観測をグラフと本文に反映する。"""

    def test_out_of_stock_rows_do_not_pollute_price_stats(self):
        """在庫切れ行は最安値・最高値・記録表・変化回数のどれにも混ざらない。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            _write_jsonl(root, "B1", [
                _rec(20, 2659), _rec(13, 2400), _rec(6, 2800),
                _oos_rec(2),
            ])
            data = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(data, root))
            ph = data["price_history"]
            self.assertEqual(ph["min_price"], 2400)
            self.assertEqual(ph["max_price"], 2800)
            self.assertEqual(ph["latest_price"], 2800)
            self.assertEqual(len(ph["points"]), 3)
            self.assertTrue(all(isinstance(r["price"], int) for r in ph["table_rows"]))

    def test_trailing_out_of_stock_is_reported_in_context(self):
        """今も在庫切れなら本文を切り替えるためのフラグと日付が入る。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            _write_jsonl(root, "B1", [
                _rec(20, 2659), _rec(13, 2400), _rec(6, 2800),
                _oos_rec(2, "この商品は現在お取り扱いできません。"),
            ])
            data = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(data, root))
            ph = data["price_history"]
            self.assertTrue(ph["out_of_stock_now"])
            self.assertEqual(ph["out_of_stock_message"], "この商品は現在お取り扱いできません。")
            self.assertEqual(
                ph["out_of_stock_checked_date"],
                _jst_day(datetime.now(timezone.utc) - timedelta(days=2)))
            self.assertEqual(
                ph["out_of_stock_since"],
                _jst_day(datetime.now(timezone.utc) - timedelta(days=6)))
            self.assertTrue(ph["spark"]["has_out_of_stock"])

    def test_span_days_matches_the_extended_axis(self):
        """本文の「過去N日間」と x 軸の窓は同じもの (#5120 追補3・追補4 と同じ規律)。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            _write_jsonl(root, "B1", [
                _rec(20, 2659), _rec(13, 2400), _rec(6, 2800), _oos_rec(2),
            ])
            data = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(data, root))
            ph = data["price_history"]
            self.assertEqual(ph["span_days"], 18)   # 20 日前 → 2 日前
            self.assertEqual(ph["spark"]["x_labels"][-1]["text"],
                             ph["out_of_stock_checked_date"])

    def test_all_time_low_badge_is_dropped_while_out_of_stock(self):
        """「今の価格が過去最安」の主張は、今の価格が無いページでは立てない。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            records = [_rec(20, 2800), _rec(13, 2700), _rec(6, 2400)]
            _write_jsonl(root, "B1", records)
            in_stock = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(in_stock, root))
            self.assertTrue(in_stock["price_history"]["all_time_low"])

            _write_jsonl(root, "B1", records + [_oos_rec(2)])
            out = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(out, root))
            self.assertFalse(out["price_history"]["all_time_low"])

    def test_interior_out_of_stock_does_not_flag_current_state(self):
        """既に復帰済みの在庫切れは本文を変えない (グラフの線種だけで足りる)。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            _write_jsonl(root, "B1", [
                _rec(20, 2659), _oos_rec(13), _rec(6, 2800), _rec(0, 2700),
            ])
            data = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(data, root))
            ph = data["price_history"]
            self.assertFalse(ph["out_of_stock_now"])
            self.assertTrue(ph["spark"]["has_out_of_stock"])

    def test_unpriced_row_without_availability_is_ignored(self):
        """在庫メッセージという根拠が無い欠測は「在庫切れだった」と描かない。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            _write_jsonl(root, "B1", [
                _rec(20, 2659), _rec(13, 2400), _rec(6, 2800),
                {"ts": (datetime.now(timezone.utc) - timedelta(days=2)).isoformat(),
                 "source": "amazon", "price": None, "availability": None},
            ])
            data = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(data, root))
            self.assertFalse(data["price_history"]["out_of_stock_now"])
            self.assertFalse(data["price_history"]["spark"]["has_out_of_stock"])

    def test_out_of_stock_is_merged_across_both_lanes(self):
        """週次レーンと日次レーンの在庫切れ観測を両方読む。"""
        with tempfile.TemporaryDirectory() as tmp:
            hist = pathlib.Path(tmp) / "price_history"
            watch = pathlib.Path(tmp) / "price_watch"
            _write_jsonl(hist, "B1", [_rec(20, 2659), _rec(13, 2400), _rec(6, 2800)])
            _write_jsonl(watch, "B1", [_oos_rec(2)])
            data = {"product": {"asin": "B1"}}
            self.assertTrue(_attach_price_history(data, hist, watch))
            self.assertTrue(data["price_history"]["out_of_stock_now"])
