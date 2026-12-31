"""記事の対象年齢が Amazon の商品情報より低くないか (quality_gate.check_target_age_vs_amazon)。

固定すること:
  - Amazon の「対象年齢 N歳以上 / Nヶ月から」を 1 つに読めたときだけ比べる (範囲・食い違いは読まない)
  - 記事の方が低ければ減点だけ (落とさない)。Amazon の表記も公式と食い違うことがあるため
  - data/age_overrides.json に確かめた値があれば比べない
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import age_semantics  # noqa: E402
import quality_gate  # noqa: E402


def _amazon(root: Path, asin: str, title: str, features=()) -> Path:
    d = root / asin
    d.mkdir(parents=True, exist_ok=True)
    item = {"title": title, "features": list(features)}
    (d / "amazon.json").write_text(json.dumps({"asin": asin, "item": item}, ensure_ascii=False), encoding="utf-8")
    return root


def _article(asin: str, target_age: str) -> dict:
    return {"product": {"asin": asin, "name": "x", "target_age": target_age}}


class AmazonMinMonthsTest(unittest.TestCase):
    def test_reads_single_value(self):
        self.assertEqual(age_semantics.amazon_min_months({"title": "x", "features": ["対象年齢:3歳以上"]}),
                         (36, "対象年齢:3歳以上"))
        self.assertEqual(age_semantics.amazon_min_months({"title": "x", "features": ["【対象年齢】24ヶ月から"]})[0], 24)
        self.assertEqual(age_semantics.amazon_min_months({"title": "x", "features": ["対象年齢 :6歳から"]})[0], 72)

    def test_range_and_conflict_are_none(self):
        self.assertIsNone(age_semantics.amazon_min_months({"title": "x", "features": ["対象年齢 3〜6歳"]}))
        self.assertIsNone(age_semantics.amazon_min_months({"title": "x", "features": ["対象年齢】お誕生~36カ月"]}))
        self.assertIsNone(age_semantics.amazon_min_months(
            {"title": "対象年齢3歳以上", "features": ["対象年齢:4歳以上"]}))
        self.assertIsNone(age_semantics.amazon_min_months(None))
        # 上限・半端な表記は下限として読まない (agy の指摘)
        for s in ("対象年齢 3歳未満", "対象年齢:36ヶ月まで", "対象年齢 1歳半から"):
            self.assertIsNone(age_semantics.amazon_min_months({"title": s}), s)
        # 「3歳以上 6歳まで」の 3 歳は下限なので読む
        self.assertEqual(age_semantics.amazon_min_months({"title": "対象年齢3歳以上 6歳まで"})[0], 36)
        self.assertEqual(age_semantics.amazon_min_months({"title": "対象年齢 3ヶ月から"})[0], 3)


    def test_reads_other_wordings(self):
        # navi-brain#305: 「対象年齢 N歳」以外の書き方
        for title, features, months in (
            ("やのまん ジグソーパズル 木製 10歳以上 | リグミー", [], 120),
            ("バドミントン", ["本製品の対象年齢は6歳以上となります。"], 72),
            ("ドミノ電車", ["付属品：ドミノカートリッジ ※6歳以上推奨"], 72),
            ("スロープトイ", ["[適用年齢]６歳以上。"], 72),
            ("ジグソーパズル 対象年齢目安:15歳以上", [], 180),
            ("磁石すうじ盤30 JB-16 知育玩具 1.5歳以上", [], 18),
            ("はじめようバッグ (対象年齢:1.5歳以上)", [], 18),
        ):
            item = {"title": title, "features": features}
            self.assertEqual(age_semantics.amazon_min_months(item)[0], months, title)

    def test_wordings_that_do_not_fix_a_lower_bound(self):
        for title, features in (
            ("知育玩具", ["【対象年齢】お誕生〜36カ月"]),
            ("知育玩具 3 4 5 6 7 8歳以上", []),
            ("マグネットブロック", ["3歳〜12歳対応", "7歳以上: 立体的な作品"]),
            ("乗用玩具", ["【対象年齢1〜5歳未満】", "別売りのトミカの対象年齢は3才以上です。"]),
            ("パズル 3〜6歳以上", []),
            ("パズル 3歳〜6歳以上", []),
            ("パズル 3歳から6歳以上", []),
            ("パズル 3, 4, 5歳以上", []),
            ("パズル", None),
        ):
            self.assertIsNone(age_semantics.amazon_min_months({"title": title, "features": features}), title)


class CheckTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())

    def test_article_younger_is_warned_not_failed(self):
        root = _amazon(self.root, "B000AGE001", "ピアノ", ["対象年齢:3歳以上"])
        r = quality_gate.check_target_age_vs_amazon(_article("B000AGE001", "1歳以上"), root)
        self.assertTrue(r.passed)
        self.assertEqual(r.score, quality_gate.TARGET_AGE_BELOW_AMAZON_SCORE)
        self.assertIn("対象年齢:3歳以上", r.message)

    def test_same_or_older_is_ok(self):
        root = _amazon(self.root, "B000AGE002", "積み木", ["対象年齢:3歳以上"])
        self.assertEqual(quality_gate.check_target_age_vs_amazon(_article("B000AGE002", "3歳以上"), root).score, 1.0)
        self.assertEqual(quality_gate.check_target_age_vs_amazon(_article("B000AGE002", "4歳以上"), root).score, 1.0)

    def test_unreadable_amazon_is_ok(self):
        root = _amazon(self.root, "B000AGE003", "積み木", ["幼児向け"])
        self.assertEqual(quality_gate.check_target_age_vs_amazon(_article("B000AGE003", "1歳以上"), root).score, 1.0)

    def test_override_skips(self):
        # B07PQRBV8V は公式で 3 歳と確かめて age_overrides.json にある (Amazon は 4 歳)
        root = _amazon(self.root, "B07PQRBV8V", "からからつみき", ["対象年齢4歳から"])
        r = quality_gate.check_target_age_vs_amazon(_article("B07PQRBV8V", "0歳以上"), root)
        self.assertEqual(r.score, 1.0)
        self.assertIn("確認済み", r.message)


if __name__ == "__main__":
    unittest.main()
