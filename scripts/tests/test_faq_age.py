"""FAQ の対象年齢がページの対象年齢と食い違わないこと (quality_gate.check_faq_age。navi-brain#305)。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import age_semantics  # noqa: E402
import quality_gate  # noqa: E402


class FaqAgeMonthsTest(unittest.TestCase):
    def test_reads(self):
        for text, months in {
            "対象年齢は3歳以上です。": 36,
            "メーカー公式の対象年齢は6歳以上ですが、3歳頃から楽しむ声もあります。": 72,
            "対象年齢は1歳6ヶ月（18ヶ月）以上です。": 18,
            "対象年齢は1歳半（18ヶ月）からです。": 18,
            "対象年齢は1.5歳以上です。": 18,
            "対象年齢は１８か月からです。": 18,
            "対象年齢は一般的に1.5歳〜3歳頃から遊べます。": 18,
            "公式の推奨年齢は4才からです。": 48,
            "対象年齢は生後6ヶ月からです。": 6,
        }.items():
            got = age_semantics.faq_age_months(text)
            self.assertIsNotNone(got, text)
            self.assertEqual(got[0], months, text)

    def test_does_not_read(self):
        for text in ("3歳未満のお子さまには与えないでください。", "公式の対象年齢の記載はありません。",
                     "対象年齢は3歳未満には向きません。",
                     "対象年齢は1歳6ヶ月未満です。", "対象年齢は1歳半までです。", "対象年齢は3歳（36ヶ月）までです。", "対象年齢は3歳ではなく6歳以上です。", "2歳頃から楽しむ声があります。", None):
            self.assertIsNone(age_semantics.faq_age_months(text), text)


class CheckFaqAgeTest(unittest.TestCase):
    def _run(self, target, faq=None, sidecar=None):
        data = {"product": {"asin": "B000000000", "name": "x", "target_age": target},
                "faq": [{"question": "何歳から？", "answer": faq}] if faq else []}
        side = {"faq_extended": [{"question": "何歳から？", "answer": sidecar}]} if sidecar else None
        return quality_gate.check_faq_age(data, side)

    def test_match_passes(self):
        self.assertTrue(self._run("3歳以上", "対象年齢は3歳以上です。", "対象年齢は3歳からです。").passed)
        self.assertTrue(self._run("1歳6ヶ月以上", "対象年齢は1歳半からです。").passed)

    def test_article_faq_mismatch_fails(self):
        self.assertFalse(self._run("6歳以上", "対象年齢は3歳以上です。").passed)

    def test_sidecar_mismatch_fails_and_names_the_file(self):
        r = self._run("6歳以上", "対象年齢は6歳以上です。", "対象年齢は3歳以上です。")
        self.assertFalse(r.passed)
        self.assertIn(".seo.json", r.message)

    def test_unknown_page_age_is_not_judged(self):
        self.assertTrue(self._run("", "対象年齢は3歳以上です。").passed)


class LoadSidecarTest(unittest.TestCase):
    def test_sibling_then_articles_dir(self):
        with tempfile.TemporaryDirectory() as td:
            staged, repo = Path(td, "staged"), Path(td, "repo")
            staged.mkdir()
            repo.mkdir()
            (repo / "a.seo.json").write_text(json.dumps({"k": "repo"}), encoding="utf-8")
            old = quality_gate.DEFAULT_ARTICLES_DIR
            quality_gate.DEFAULT_ARTICLES_DIR = repo
            try:
                self.assertEqual(quality_gate.load_seo_sidecar(staged / "a.json"), {"k": "repo"})
                (staged / "a.seo.json").write_text(json.dumps({"k": "near"}), encoding="utf-8")
                self.assertEqual(quality_gate.load_seo_sidecar(staged / "a.json"), {"k": "near"})
                self.assertEqual(quality_gate.load_seo_sidecar(staged / "b.json"), {})
                (staged / "a.seo.json").write_text("{", encoding="utf-8")
                self.assertEqual(quality_gate.load_seo_sidecar(staged / "a.json"), {})
            finally:
                quality_gate.DEFAULT_ARTICLES_DIR = old


if __name__ == "__main__":
    unittest.main()
