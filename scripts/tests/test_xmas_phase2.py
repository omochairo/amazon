"""navi-brain#214 第 2 弾: 男の子・女の子・学年のクリスマスページと小学生のまとめ。

固定したいのは:
  - 声の性別は購入者・レビュー記事の声だけから読む (メーカーの「女児向け」は数えない。「男女問わず」は手がかりにしない)
  - 男女のページは声のある商品を先に並べ、タイプの加点は声の加点の 3 分の 1 まで
  - もう一方の性別にだけ声がある商品は上位 3 件に置かない
  - 同じ年齢の男女・男女共通のページは 15 件中 7 件までしか重ならない。声の少ない男女のページは作らない
  - 学年のページは対象年齢の下限の窓で選び、高学年は 8〜9 歳〜を減点。予算は 1 万 5 千円まで
  - 小学生のまとめは学年ページの上位 4 件ずつ (同じ商品は先の学年に残す)。学年ページが無ければ空
"""
from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import build_category_hubs as bch  # noqa: E402
import xmas_page as xp  # noqa: E402
from build_feature_lists import ArticleRecord  # noqa: E402


def _rec(asin, ivs_100=80, best_price=5000):
    return ArticleRecord(asin=asin, slug=asin, name=f"商品 {asin} のなまえ", image=None, ivs_score=4.5,
                         ivs_100=ivs_100, best_price=best_price, best_platform="Amazon",
                         amazon_url=f"https://www.amazon.co.jp/dp/{asin}")


class VoiceGendersTest(unittest.TestCase):
    def test_reads_buyer_voices_and_notes(self):
        raw = {"review_signals": {"segment_voices": [{"segment_label": "3歳の息子に", "summary": "毎日遊ぶ"}]},
               "sources": [{"id": "a", "author": "購入者レビュー", "notes": "娘へのクリスマスに購入"}]}
        self.assertEqual(xp.voice_genders(raw), frozenset({"boy", "girl"}))

    def test_ignores_maker_copy_and_both_phrases(self):
        raw = {"review_signals": {"high_points": [{"text": "男の子も女の子も楽しめる"}, "男女問わず人気"]},
               "sources": [{"id": "m", "author": "メーカー公式", "notes": "女の子に人気のシリーズ"}]}
        self.assertEqual(xp.voice_genders(raw), frozenset())

    def test_empty(self):
        self.assertEqual(xp.voice_genders({}), frozenset())


class GenderBonusTest(unittest.TestCase):
    PAGE = bch.XMAS_PAGES["xmas-age-3-boy"]

    def test_voice_first_and_type_bonus_is_small(self):
        genders = {"V": frozenset({"boy"})}
        types = {"V": None, "T": "vehicle"}
        bonus = bch.xmas_page_bonus(self.PAGE, genders, types, {"3-boy": {"vehicle": 1.0}})
        self.assertEqual(bonus(_rec("V")), bch.XMAS_VOICE_BONUS)
        self.assertEqual(bonus(_rec("T")), bch.XMAS_TYPE_BONUS_MAX)
        self.assertLessEqual(bch.XMAS_TYPE_BONUS_MAX * 3, bch.XMAS_VOICE_BONUS)
        self.assertIsNone(bch.xmas_page_bonus(bch.XMAS_PAGES["xmas-age-3"], genders, types, {}))

    def test_voice_groups_need_enough_voices_for_weights(self):
        recs = [_rec(f"A{i:02d}") for i in range(bch.XMAS_TYPE_MIN_VOICED)]
        mm = {r.asin: 36 for r in recs}
        genders = {r.asin: frozenset({"boy"}) for r in recs}
        types = {r.asin: ("vehicle" if i % 3 else "build") for i, r in enumerate(recs)}
        groups = bch.xmas_voice_groups(recs, mm, genders, types, min_ivs=0.0)
        self.assertEqual(groups["3-boy"]["voiced"], bch.XMAS_TYPE_MIN_VOICED)
        self.assertEqual(groups["3-boy"]["weights"]["vehicle"], 1.0)
        few = bch.xmas_voice_groups(recs[:3], mm, genders, types, min_ivs=0.0)
        self.assertEqual(few["3-boy"]["weights"], {})
        self.assertEqual(few["3-girl"]["voiced"], 0)


class DemoteOtherGenderTest(unittest.TestCase):
    def test_other_gender_only_leaves_top3(self):
        items = [_rec(a) for a in "ABCDE"]
        genders = {"A": frozenset({"girl"}), "B": frozenset({"boy", "girl"}), "D": frozenset({"girl"})}
        got = [r.asin for r in bch.demote_other_gender(items, genders, "boy")]
        self.assertEqual(got[:3], ["B", "C", "E"])
        self.assertEqual(sorted(got), list("ABCDE"))


class GradeScoreTest(unittest.TestCase):
    HIGH = bch.XMAS_PAGES["xmas-grade-high"]
    LOW = bch.XMAS_PAGES["xmas-grade-low"]

    def test_high_grade_window_and_penalty(self):
        rec = _rec("A", ivs_100=80, best_price=6000)
        self.assertAlmostEqual(bch.xmas_score(rec, 120, self.HIGH), 20 + 14 + 80 * 0.45)
        self.assertAlmostEqual(bch.xmas_score(rec, 100, self.HIGH), bch.XMAS_GRADE_PENALTY + 14 + 80 * 0.45)
        self.assertIsNone(bch.xmas_score(rec, 90, self.HIGH))

    def test_low_grade_window_and_budget(self):
        self.assertAlmostEqual(bch.xmas_score(_rec("A", 80, 6000), 60, self.LOW), 14 + 14 + 80 * 0.45)
        self.assertIsNone(bch.xmas_score(_rec("A", 80, 6000), 96, self.LOW))
        self.assertIsNotNone(bch.xmas_score(_rec("A", 80, 15000), 72, self.LOW))
        self.assertIsNone(bch.xmas_score(_rec("A", 80, 15001), 72, self.LOW))


class BuildGenderPagesTest(unittest.TestCase):
    def _pool(self, prefix, n, mm, genders=None, g=None, ivs=95):
        out = []
        for i in range(n):
            r = _rec(f"{prefix}{i:02d}", ivs_100=ivs - i)
            mm[r.asin] = 36
            if g:
                genders[r.asin] = frozenset(g)
            out.append(r)
        return out

    def test_pairs_overlap_at_most_seven_and_common_skips_single_gender(self):
        mm, genders = {}, {}
        recs = (self._pool("B", 10, mm, genders, {"boy"}) + self._pool("G", 10, mm, genders, {"girl"})
                + self._pool("N", 20, mm, ivs=90))
        accepted, skipped = bch.build_xmas_pages(recs, mm, {}, {}, min_ivs=0.0, genders=genders)
        for k in ("xmas-age-3-boy", "xmas-age-3-girl", "xmas-age-3"):
            self.assertIn(k, accepted, skipped)
        sets = {k: {r.asin for r in accepted[k]} for k in ("xmas-age-3-boy", "xmas-age-3-girl", "xmas-age-3")}
        self.assertLessEqual(len(sets["xmas-age-3-boy"] & sets["xmas-age-3-girl"]), bch.XMAS_PAIR_SHARED_MAX)
        self.assertLessEqual(len(sets["xmas-age-3-boy"] & sets["xmas-age-3"]), bch.XMAS_PAIR_SHARED_MAX)
        # 男女共通のページには、どちらか一方の性別にだけ声がある商品を入れない
        self.assertFalse(any(a[0] in "BG" for a in sets["xmas-age-3"]))
        # 男の子のページは声のある商品が先
        self.assertTrue(all(r.asin.startswith("B") for r in accepted["xmas-age-3-boy"][:10]))

    def test_common_page_keeps_voices_of_unbuilt_gender(self):
        # 女の子のページは声が足りず作らない → 女の子にだけ声がある商品は男女共通のページに残る
        mm, genders = {}, {}
        recs = (self._pool("B", 10, mm, genders, {"boy"}) + self._pool("G", 3, mm, genders, {"girl"}, ivs=99)
                + self._pool("N", 20, mm, ivs=90))
        accepted, skipped = bch.build_xmas_pages(recs, mm, {}, {}, min_ivs=0.0, genders=genders)
        self.assertIn("xmas-age-3-boy", accepted)
        self.assertTrue(skipped["xmas-age-3-girl"].startswith("too_few_voiced"))
        common = {r.asin for r in accepted["xmas-age-3"]}
        self.assertTrue({"G00", "G01", "G02"} <= common)
        self.assertFalse(any(a.startswith("B") for a in common))

    def test_gender_page_without_voices_is_not_built(self):
        mm = {}
        recs = self._pool("N", 30, mm)
        accepted, skipped = bch.build_xmas_pages(recs, mm, {}, {}, min_ivs=0.0, genders={})
        self.assertTrue(skipped["xmas-age-3-boy"].startswith("too_few_voiced"))
        self.assertIn("xmas-age-3", accepted)


class SchoolItemsTest(unittest.TestCase):
    def test_four_per_grade_deduped(self):
        low = [_rec(f"L{i}") for i in range(6)]
        mid = [low[0]] + [_rec(f"M{i}") for i in range(6)]
        items, rows = bch._xmas_school_items({"xmas-grade-low": low, "xmas-grade-mid": mid})
        self.assertEqual([r.asin for r in items], ["L0", "L1", "L2", "L3", "M0", "M1", "M2", "M3"])
        self.assertEqual([g["key"] for g in rows], ["xmas-grade-low", "xmas-grade-mid"])
        self.assertEqual(rows[1]["count"], 7)

    def test_empty_without_grade_pages(self):
        self.assertEqual(bch._xmas_school_items({}), ([], []))


class Phase2FaqTest(unittest.TestCase):
    def test_budget_label(self):
        self.assertEqual(xp.budget_label(10000), "1万円")
        self.assertEqual(xp.budget_label(15000), "1万5千円")

    def test_gender_faq_speaks_of_voices(self):
        page = bch.XMAS_PAGES["xmas-age-3-girl"]
        vg = {"voiced": 20, "types": [{"key": "pretend", "label": "なりきる・ごっこ遊び", "count": 9}]}
        link = [{"label": "3歳のクリスマスプレゼント（男女共通）", "url": "/xmas-age-3/"}]
        faq = xp.build_faq(page, prices=[3000, 5000], stockout=0, n_items=15, younger_ok=0, characters=[],
                           type_counts=[], price_fetched_at=None, older_min=0, voice_group=vg, gender_links=link)
        q = next(f for f in faq if "女の子向け" in f["q"])
        self.assertIn("贈った相手として「女の子」", q["a"])
        self.assertIn("20件", q["a"])
        self.assertEqual(q["links"], link)
        # 男女共通のページを作らなかった日はリンクしない
        faq = xp.build_faq(page, prices=[3000], stockout=0, n_items=15, younger_ok=0, characters=[],
                           type_counts=[], price_fetched_at=None, older_min=0, voice_group=vg)
        self.assertNotIn("links", next(f for f in faq if "女の子向け" in f["q"]))

    def test_gender_links_only_for_built_pages(self):
        boy, common = bch.XMAS_PAGES["xmas-age-3-boy"], bch.XMAS_PAGES["xmas-age-3"]
        self.assertEqual(bch._xmas_gender_links(boy, {}), [])
        self.assertEqual(bch._xmas_gender_links(boy, {"xmas-age-3": [1]})[0]["url"], "/xmas-age-3/")
        got = bch._xmas_gender_links(common, {"xmas-age-3-girl": [1]})
        self.assertEqual([g["gender"] for g in got], ["girl"])

    def test_no_dev_stage_for_eight_and_up(self):
        self.assertEqual(xp._dev_stage_key(72), "72m")
        self.assertIsNone(xp._dev_stage_key(96))

    def test_grade_faq_explains_budget(self):
        page = bch.XMAS_PAGES["xmas-grade-mid"]
        faq = xp.build_faq(page, prices=[3000, 12000], stockout=0, n_items=15, younger_ok=2, characters=[],
                           type_counts=[], price_fetched_at=None, older_min=0)
        self.assertTrue(any("1万5千円" in f["q"] for f in faq))
        self.assertIn("1万5千円までの商品", faq[0]["a"])

    def test_age_phrase_uses_age_label(self):
        self.assertEqual(xp._age_phrase(36, bch.XMAS_PAGES["xmas-age-3-boy"]), "3歳ちょうどから遊べる")
        self.assertEqual(xp._age_phrase(120, bch.XMAS_PAGES["xmas-grade-high"]), "小学校高学年（10歳）から遊べる")



class ReportPathTest(unittest.TestCase):
    """GA4 の集計で、新しいクリスマスのページもクリスマスの列・表に入る。"""

    def test_paths(self):
        import format_affiliate_click_report as far
        import format_ga4_report as fgr
        new = ["/xmas-age-3-boy/", "/xmas-age-5-girl/", "/xmas-grade-high/"]
        self.assertTrue(all(fgr._XMAS_PATH_RE.fullmatch(p) for p in new + ["/xmas/", "/xmas-age-3/"]))
        self.assertIsNone(fgr._XMAS_PATH_RE.fullmatch("/xmas-age-x/"))
        self.assertTrue(all(far._XMAS_PATH_RE.match(p) for p in new))
        order = sorted(["/xmas-grade-low/", "/xmas-age-6/", "/xmas-age-3-girl/", "/xmas-age-3/", "/xmas-age-3-boy/"],
                       key=far._xmas_page_order)
        self.assertEqual(order, ["/xmas-age-3/", "/xmas-age-3-boy/", "/xmas-age-3-girl/", "/xmas-age-6/",
                                 "/xmas-grade-low/"])


if __name__ == "__main__":
    unittest.main()
