"""Amazon の商品情報から基本スペック表に補う項目 (scripts/amazon_specs.py)。

固定すること:
  - ブロック・パズルは title / features のピース数を「ピース数: N ピース」で足す
  - 型番の末尾・色ごとの数・「×3」の掛け算は拾わない。候補が 2 つ以上に割れたら足さない
  - 記事の technical_specs に既にピース数・人数・時間があれば足さない
  - ゲームは遊べる人数・遊ぶ時間を足す。ゲーム以外の種類には足さない
  - build_post._attach_amazon_specs は technical_specs.other の末尾に足し、無ければ作る
"""
from __future__ import annotations

import pathlib
import sys
import tempfile
import unittest

THIS_DIR = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(THIS_DIR.parent))

import amazon_specs  # noqa: E402
import build_post  # noqa: E402

BLOCKS = [{"id": "x1", "name": "ブロック", "root": "おもちゃ"}]
GAMES = [{"id": "x2", "name": "ボードゲーム", "root": "おもちゃ"}]
DOLLS = [{"id": "x3", "name": "ぬいぐるみ", "root": "おもちゃ"}]


def _item(title, features=(), nodes=BLOCKS):
    return {"title": title, "features": list(features), "browse_nodes": nodes}


def _data(name="商品", specs=None):
    d = {"product": {"asin": "B000TEST01", "name": name}}
    if specs is not None:
        d["technical_specs"] = specs
    return d


class PieceCountTest(unittest.TestCase):
    def test_title_and_features(self):
        self.assertEqual(amazon_specs.piece_count(_item("Geomag ゲオマグ 274 クラシック 142pcs")), "142ピース")
        self.assertEqual(amazon_specs.piece_count(_item("つみき", ["セット内容: 240ピース"])), "240ピース")
        self.assertEqual(amazon_specs.piece_count(_item("ブロック 88パーツ")), "88パーツ".replace("パーツ", "ピース"))

    def test_not_model_number_or_per_color(self):
        self.assertIsNone(amazon_specs.piece_count(_item("脳ストレッチ TBB-05 ピースを取り出し")))
        self.assertIsNone(amazon_specs.piece_count(_item("LaQ", ["3色各20pcs入り"])))
        self.assertIsNone(amazon_specs.piece_count(_item("マグネット 20pcs×3")))

    def test_comma_range_and_circled(self):
        self.assertEqual(amazon_specs.piece_count(_item("ジグソーパズル 1,000ピース")), "1000ピース")
        self.assertIsNone(amazon_specs.piece_count(_item("パズル 16〜20ピース")))
        self.assertIsNone(amazon_specs.piece_count(_item("パズル 8/12/16ピース")))
        self.assertIsNone(amazon_specs.piece_count(_item("マグネット 3×20pcs")))
        self.assertIsNone(amazon_specs.piece_count(_item("LaQ", ["各 20pcs入り"])))
        self.assertIsNone(amazon_specs.piece_count(_item("パズル", ["②ピースを外して遊ぶ"])))

    def test_agy_checked_cases(self):
        # 2026-12-06 に agy が全 212 件を照合して誤りと判定した型
        self.assertEqual(amazon_specs.piece_count(_item("ブロック 400ピース以上")), "400ピース以上")
        self.assertEqual(amazon_specs.piece_count(_item("ブロック ランダム500g 90ピース相当")), "約90ピース")
        self.assertIsNone(amazon_specs.piece_count(_item("アイロンビーズ 480ピース+40枚増量中")))
        self.assertIsNone(amazon_specs.piece_count(_item("頭、服、ズボンの3パーツを組み替える")))

    def test_ambiguous_is_none(self):
        self.assertIsNone(amazon_specs.piece_count(_item("パズル（16ピース／20ピース）")))
        self.assertIsNone(amazon_specs.piece_count(_item("交換パーツ付き")))

    def test_same_number_twice_is_fine(self):
        self.assertEqual(amazon_specs.piece_count(_item("150ピース", ["150 ピース入り"])), "150ピース")
        # 同じ文で言い直すだけなら読む
        self.assertEqual(amazon_specs.piece_count(_item("x", ["【157ピースの大ボリューム】157ピース入り"])), "157ピース")
        self.assertEqual(amazon_specs.piece_count(
            _item("x", ["ひらがな76ピース:あいうえおから濁音・半濁音まで、ひらがな76ピースを収録"])), "76ピース")

    def test_breakdown_list_is_none(self):
        # 読点で区切った内訳は全体の数ではない (ドミノ 240 個を 120 と読んでいた)
        self.assertIsNone(amazon_specs.piece_count(
            _item("ドミノ 合計240個", ["セット内容:ドミノ 小さいサイズ120ピース、大きいサイズ120ピース 、ギミック24種類"])))
        self.assertIsNone(amazon_specs.piece_count(
            _item("x", ["分数パズル円ピース 55ピース、分数パズルバーピース 55ピース、ガイドブック 1冊"])))
        # 内訳だけ読み飛ばし、全体の数は読む (agy の指摘)
        self.assertEqual(amazon_specs.piece_count(
            _item("ドミノ 合計240ピース", ["セット内容:小さいサイズ120ピース、大きいサイズ120ピース"])), "240ピース")
        # 全体の数になりえない「3パーツ」「1ピース」は内訳の相手に数えない
        self.assertEqual(amazon_specs.piece_count(_item("x", ["ブロック 150ピース、基本の3パーツ"])), "150ピース")
        self.assertEqual(amazon_specs.piece_count(_item("x", ["150ピース、1ピースあたり約3cm"])), "150ピース")
        # 2 つのパズルの組 (「39+23ピース」) は決めない
        self.assertIsNone(amazon_specs.piece_count(
            _item("パズル 39+23ピース", ["【ピース数】スーパーマリオ:39ピース、土管:23ピース"])))
        # シリーズの一覧 (「30ピース、55ピース、80ピースと成長に合わせて」) は読み飛ばし、商品名の数を読む
        self.assertEqual(amazon_specs.piece_count(
            _item("はじめてのパズル55ピース", ["30ピース、55ピース、80ピースと成長に合わせて"])), "55ピース")


class MissingLinesTest(unittest.TestCase):
    def test_blocks_add_piece_count(self):
        self.assertEqual(amazon_specs.missing_spec_lines(_data(), _item("ブロック 122ピース")),
                         ["ピース数: 122ピース"])

    def test_already_written_is_skipped(self):
        d = _data(specs={"other": ["ピース数: 122"]})
        self.assertEqual(amazon_specs.missing_spec_lines(d, _item("ブロック 122ピース")), [])
        d = _data(specs={"other": ["122パーツ"]})
        self.assertEqual(amazon_specs.missing_spec_lines(d, _item("ブロック 122ピース")), [])

    def test_players_written_in_other_style_is_skipped(self):
        item = _item("カードゲーム", ["プレイ人数:2~4人", "プレイ時間:約15分"], nodes=GAMES)
        d = _data(specs={"other": ["プレイ人数: 2人", "プレイ時間: 15分程度"]})
        self.assertEqual(amazon_specs.missing_spec_lines(d, item), [])

    def test_games_players_and_time(self):
        item = _item("カードゲーム", ["プレイ人数:2~4人", "プレイ時間:約15分"], nodes=GAMES)
        self.assertEqual(amazon_specs.missing_spec_lines(_data(), item),
                         ["遊べる人数: 2〜4人", "遊ぶ時間: 約15分"])
        d = _data(specs={"other": ["プレイ人数: 2〜4人"]})
        self.assertEqual(amazon_specs.missing_spec_lines(d, item), ["遊ぶ時間: 約15分"])

    def test_players_and_time_agy_checked_cases(self):
        self.assertEqual(amazon_specs.players(_item("ビンゴ", ["2人以上のプレイヤー向け", "最大12人のプレイヤー"], GAMES)),
                         "2〜12人")
        self.assertIsNone(amazon_specs.players(_item("ビンゴ", ["24人用のビンゴカード"], GAMES)))
        self.assertEqual(amazon_specs.play_time(_item("ゲーム", ["プレイ時間は15分～20分程度"])), "15〜20分")
        self.assertEqual(amazon_specs.play_time(_item("ゲーム", ["プレイ時間：15分～　プレイ人数：2～4人"])), "15分〜")
        self.assertEqual(amazon_specs.play_time(_item("ゲーム", ["プレイ時間:約10分"])), "約10分")
        self.assertEqual(amazon_specs.play_time(_item("ゲーム", ["プレイ時間:10~20分"])), "10〜20分")
        # 分の付かない値は読まない (Codex の指摘)
        self.assertIsNone(amazon_specs.play_time(_item("ゲーム", ["プレイ時間15秒"])))
        self.assertIsNone(amazon_specs.play_time(_item("ゲーム", ["プレイ時間: 2〜4人"])))

    def test_other_types_untouched(self):
        self.assertEqual(amazon_specs.missing_spec_lines(_data(), _item("ぬいぐるみ 2ピース", nodes=DOLLS)), [])

    def test_no_item(self):
        self.assertEqual(amazon_specs.missing_spec_lines(_data(), None), [])


class BodySizeTest(unittest.TestCase):
    """本体の大きさ・重さ (2026-12-27)。本体と分かる値が 1 通りのときだけ、記事に無ければ足す。"""

    def _lines(self, *features, **kw):
        return amazon_specs.missing_spec_lines(_data(**kw), _item("ぬいぐるみ", features, nodes=DOLLS))

    def test_labelled_values(self):
        self.assertEqual(self._lines("●商品サイズ：約20×15×5cm"), ["本体サイズ: 約20×15×5cm"])
        self.assertEqual(self._lines("本体サイズ(約):幅30cm x 奥行20cm"), ["本体サイズ: 幅30cm×奥行20cm(約)"])
        self.assertEqual(self._lines("ジグソーパズル 完成サイズ26×37.5cm 5歳以上"), ["完成サイズ: 26×37.5cm"])
        self.assertEqual(self._lines("サイズ – （約）高さ11cm ｘ 長さ22cm ｘ 幅7cm／ピース数：22"),
                         ["サイズ: 高さ11cm×長さ22cm×幅7cm(約)"])
        self.assertEqual(self._lines("【本体重量】約450g"), ["本体の重さ: 約450g"])

    def test_not_the_body(self):
        for f in ("パッケージサイズ:14×13.5×6.6cm", "梱包サイズ:14×13×6cm", "サイズ:18×8×8cm", "カードサイズ:9×6cm",
                  "サイズ – ヒマワリ:（約）高さ54cm × 幅41cm × 奥行5cm", "製品サイズ:W525×D690~990×H680mm",
                  "本体サイズ:20×15×5", "梱包重量:450g", "耐荷重量:30kg", "本体サイズ:20×15×5cm(パッケージ)", "外箱・商品サイズ:25×20×8cm",
                  "付属品: サイコロ(本体サイズ: 2×2×2cm)", "本体サイズ:20×15×5cm、30×20×8cm", "本体サイズ: 20×15×5cm / w30×d20×h8cm",
                  "本体サイズ: 10×10cm×2個", "本体重量: 500g-800g", "本体重量: 500g/箱", "サイズ - 63×88mm"):
            self.assertEqual(self._lines(f), [], f)

    def test_two_values_is_none(self):
        self.assertEqual(self._lines("本体サイズ:20×15×5cm", "本体サイズ:30×15×5cm"), [])
        self.assertEqual(self._lines("本体サイズ:20×15×5cm", "本体サイズ:約20×15×5cm"), ["本体サイズ: 20×15×5cm"])

    def test_already_written(self):
        f = "本体サイズ:20×15×5cm"
        self.assertEqual(self._lines(f, specs={"dimensions": "20×15×5cm"}), [])
        self.assertEqual(self._lines(f, specs={"other": ["高さ: 約20cm"]}), [])
        d = _data()
        d["faq"] = [{"question": "大きさは？", "answer": "20×15×5cmです。"}]
        self.assertEqual(amazon_specs.missing_spec_lines(d, _item("x", [f], nodes=DOLLS)), [])


class AttachTest(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())

    def test_creates_specs(self):
        d = _data()
        idx = {"B000TEST01": _item("ブロック 122ピース")}
        self.assertEqual(build_post._attach_amazon_specs(d, idx, self.tmp), ["ピース数: 122ピース"])
        self.assertEqual(d["technical_specs"], {"other": ["ピース数: 122ピース"]})

    def test_appends_to_existing_other(self):
        d = _data(specs={"weight": "500g", "other": "日本製"})
        idx = {"B000TEST01": _item("ブロック 122ピース")}
        build_post._attach_amazon_specs(d, idx, self.tmp)
        self.assertEqual(d["technical_specs"], {"weight": "500g", "other": ["日本製", "ピース数: 122ピース"]})

    def test_nothing_found_leaves_data(self):
        d = _data()
        self.assertEqual(build_post._attach_amazon_specs(d, {}, self.tmp), [])
        self.assertNotIn("technical_specs", d)


if __name__ == "__main__":
    unittest.main()
