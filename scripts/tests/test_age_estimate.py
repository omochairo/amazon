"""#9217: FAQ が「公式の対象年齢の記載は無い」と答えている記事の年齢は目安扱い。"""
from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile
import unittest

THIS_DIR = os.path.dirname(os.path.abspath(__file__))
SCRIPTS_DIR = os.path.dirname(THIS_DIR)
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import age_semantics  # noqa: E402
import score_calculator  # noqa: E402
from brand_normalizer import NormalizedBrand  # noqa: E402

NO_AGE_ANSWERS = [
    "明確な対象年齢の記載はありませんが、2歳頃から遊べる設計です。",
    "公式の対象年齢は明記されていませんが、細かな操作があるため3歳頃からが目安です。",
    "対象年齢は特に明記されていませんが、簡単な計算ができる年齢から楽しめます。",
    "明確な対象年齢の下限は記載されていませんが、一般的には3歳頃からです。",
    "公式の推奨年齢に明確な記載はありませんが、音楽に合わせて楽しめます。",
    "対象年齢は明確に設定されていませんが、小さなパーツが含まれます。",
    "対象年齢の指定はありませんが、3歳頃からが目安です。",
    "本品は公式に年齢指定が明記されていませんが、3歳以上に適しています。",
    "対象年齢は販売ページの仕様上、明確な記載がありませんが、3歳以上が目安です。",
    "対象年齢の記載はない。",
]


def _article(answer: str, asin: str = "B000TEST01", target_age: str = "2歳〜") -> dict:
    return {
        "product": {"asin": asin, "target_age": target_age},
        "faq": [{"question": "何歳から遊べますか？", "answer": answer}],
    }


class FaqSaysNoOfficialAgeTest(unittest.TestCase):
    def test_detects_no_official_age_phrasings(self):
        for a in NO_AGE_ANSWERS:
            with self.subTest(a=a):
                self.assertTrue(age_semantics.faq_says_no_official_age(_article(a)))

    def test_stated_age_is_not_flagged(self):
        for a in ("対象年齢は3歳以上です。小さな部品に注意してください。",
                  "メーカーの対象年齢は6歳以上と明記されています。",
                  "対象年齢は3歳以上と明記されており、不安はありません。",
                  "対象年齢の記載があり、問題はありません。",
                  "対象年齢は3歳以上と明記されていますが、上限年齢の記載はありません。",
                  "年齢別の遊び方の記載はありませんが、対象年齢は3歳以上です。"):
            with self.subTest(a=a):
                self.assertFalse(age_semantics.faq_says_no_official_age(_article(a)))

    def test_faq_extended_is_read(self):
        raw = {"product": {"asin": "B000TEST01"},
               "faq_extended": [{"question": "q", "answer": NO_AGE_ANSWERS[0]}]}
        self.assertTrue(age_semantics.faq_says_no_official_age(raw))

    def test_override_with_source_wins(self):
        with tempfile.TemporaryDirectory() as td:
            p = pathlib.Path(td) / "age_overrides.json"
            p.write_text(json.dumps({"overrides": {"B000TEST01": {
                "age_min_months": 36, "source": "https://example.com/"}}}), encoding="utf-8")
            raw = _article(NO_AGE_ANSWERS[0])
            self.assertFalse(age_semantics.age_is_estimate(raw, p))
            self.assertTrue(age_semantics.age_is_estimate(_article(NO_AGE_ANSWERS[0], "B000OTHER1"), p))


class AgeFitScoreEstimateTest(unittest.TestCase):
    def _score(self, article):
        brand = NormalizedBrand(canonical="", tier="D", region="unknown")
        r = score_calculator.calculate(article, brand)
        return r

    def test_estimate_is_not_full_marks(self):
        r = self._score(_article(NO_AGE_ANSWERS[0]))
        self.assertEqual(r.breakdown["age_fit"], 6)
        self.assertTrue(any("目安" in x for x in r.rationale))

    def test_stated_age_keeps_full_marks(self):
        r = self._score(_article("対象年齢は3歳以上です。"))
        self.assertEqual(r.breakdown["age_fit"], 10)

    def test_persona_only_age_is_estimate_not_missing(self):
        # 商品の項目に年齢が無く「こんな方へ」にだけある: 冒頭に年齢が出るので
        # 「商品ページに準じます」(4) ではなく、目安 (6) として採点する (2026-12-06)
        raw = {"product": {"asin": "B000TEST09"}, "persona_fit": {"age_range": "3歳〜6歳"}}
        self.assertTrue(age_semantics.age_is_estimate(raw))
        r = self._score(raw)
        self.assertEqual(r.breakdown["age_fit"], 6)
        self.assertTrue(any("『3歳〜6歳』は目安" in x for x in r.rationale))

    def test_spec_table_age_is_stated(self):
        # 基本スペック表に「対象年齢」の行があれば、それで採点する (目安ではない)
        raw = {"product": {"asin": "B000TEST10"}, "persona_fit": {"age_range": "6歳以上"},
               "technical_specs": {"other": ["対象年齢: 6才以上"]}}
        self.assertFalse(age_semantics.age_is_estimate(raw))
        self.assertEqual(self._score(raw).breakdown["age_fit"], 10)

    def test_non_age_text_stays_missing(self):
        # 「対象年齢の記載なし」で採点しない (agy の指摘。実データに 1 本)
        raw = {"product": {"asin": "B000TEST12"}, "persona_fit": {"age_range": "対象年齢の記載なし"},
               "technical_specs": {"other": ["対象年齢の記載なし"]}}
        self.assertEqual(self._score(raw).breakdown["age_fit"], 4)
        self.assertFalse(age_semantics.age_is_estimate(raw))

    def test_spec_other_as_string(self):
        # technical_specs.other が 1 行の文字列でも 1 文字ずつ読まない
        raw = {"product": {"asin": "B000TEST13"}, "technical_specs": {"other": "対象年齢: 3才以上"}}
        self.assertEqual(age_semantics.article_age_text(raw), "対象年齢: 3才以上")

    def test_seasonal_decoration_has_no_play_age(self):
        # 五月人形の「0歳〜」で「安全に遊び始められる年齢が明確」と書かない (#9186)
        raw = {"product": {"asin": "B000TEST11", "name": "五月人形 兜飾り", "target_age": "0歳〜"}}
        r = self._score(raw)
        self.assertEqual(r.breakdown["age_fit"], 4)
        self.assertFalse(any("明確" in x for x in r.rationale))


class OverrideReachesHeaderAndScoreTest(unittest.TestCase):
    """#9217: override は年齢で絞る機能だけでなく、表示・点数・FAQ にも効く。"""

    def _ov(self, td, asin="B000TEST01", months=72, source="https://example.com/"):
        p = pathlib.Path(td) / "data" / "age_overrides.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"overrides": {asin: {
            "age_min_months": months, "source": source, "quote": "対象年齢 6歳以上"}}}),
            encoding="utf-8")
        return p

    def test_months_label(self):
        self.assertEqual(age_semantics.months_label(72), "6歳以上")
        self.assertEqual(age_semantics.months_label(18), "18ヶ月以上")

    def test_override_label(self):
        with tempfile.TemporaryDirectory() as td:
            p = self._ov(td)
            self.assertEqual(age_semantics.override_age_label(_article("x"), p), "6歳以上")
            self.assertIsNone(age_semantics.override_age_label(_article("x", "B000OTHER1"), p))

    def test_override_scores_as_stated(self):
        with tempfile.TemporaryDirectory() as td:
            self._ov(td)
            art = _article(NO_AGE_ANSWERS[0], target_age="")
            brand = NormalizedBrand(canonical="", tier="D", region="unknown")
            r = score_calculator.calculate(art, brand, repo_root=pathlib.Path(td))
            self.assertEqual(r.breakdown["age_fit"], 10)
            self.assertTrue(any("メーカー公表の対象年齢は6歳以上" in x for x in r.rationale))

    def test_shop_page_source_is_not_called_official(self):
        with tempfile.TemporaryDirectory() as td:
            p = self._ov(td, source="https://www.amazon.co.jp/dp/B000TEST01")
            self.assertEqual(age_semantics.override_age_source(_article("x"), p), "販売ページの表示")
            art = _article(NO_AGE_ANSWERS[0], target_age="")
            brand = NormalizedBrand(canonical="", tier="D", region="unknown")
            r = score_calculator.calculate(art, brand, repo_root=pathlib.Path(td))
            self.assertTrue(any("販売ページの対象年齢は6歳以上" in x for x in r.rationale))
            self.assertFalse(any("メーカー公表" in x for x in r.rationale))

    def test_source_label(self):
        with tempfile.TemporaryDirectory() as td:
            p = self._ov(td)
            self.assertEqual(age_semantics.override_age_source(_article("x"), p), "メーカー公表")
            self.assertIsNone(age_semantics.override_age_source(_article("x", "B000OTHER1"), p))
        for url, label in (("https://item.rakuten.co.jp/a/b/", "販売ページの表示"),
                           ("https://store.shopping.yahoo.co.jp/a/b.html", "販売ページの表示"),
                           ("https://www.lego.com/ja-jp/", "メーカー公表"),
                           ("https://notamazon.co.jp/", "メーカー公表")):
            self.assertEqual(age_semantics.age_source_label(url), label)


if __name__ == "__main__":
    unittest.main()
