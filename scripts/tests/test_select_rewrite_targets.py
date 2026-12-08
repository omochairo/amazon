"""Unit tests for select_rewrite_targets.py (Issue #812 Phase 1).

Coverage:
1. collect_candidates - parses primary article JSONs, skips .quality/.enrichment/.seo
   sidecars and slugs that don't match YYYY-MM-DD-ASIN。
   #4826 項目4: quality sidecar の読み取り (_load_quality) は削除した。sidecar の
   生成は quality_gate 側で廃止済みで実体も 0 件、読んでも必ず (None, None) が
   返るだけの経路だった。順序への影響は 2026-08-09 に既に外してある。
2. select - priority key: pre-v7 (slug date < HOW_TO_CHOOSE_ENFORCE_FROM) ranks
   above post-v7; within the same generation, older date wins; total_score は
   順序に影響しない (2026-08-09 に外した。理由は select_rewrite_targets の docstring);
   exclude-set filters ASINs.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

THIS_DIR = os.path.dirname(os.path.abspath(__file__))
SCRIPTS_DIR = os.path.dirname(THIS_DIR)
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import select_rewrite_targets as srt  # noqa: E402


def _write_article(d: str, slug: str, quality: dict | None = None) -> None:
    """Create a minimal primary article JSON + optional quality sidecar."""
    with open(os.path.join(d, f"{slug}.json"), "w", encoding="utf-8") as f:
        json.dump({"slug": slug, "title": "x"}, f)
    if quality is not None:
        with open(os.path.join(d, f"{slug}.quality.json"), "w", encoding="utf-8") as f:
            json.dump(quality, f)


class CollectCandidatesTest(unittest.TestCase):
    def test_skips_sidecars_and_bad_slugs(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            _write_article(d, "2026-05-11-B00I7JXEEA", {"total_score": 92, "passed": False})
            _write_article(d, "2026-05-12-B0CQY911ZP", {"total_score": 98, "passed": True})
            _write_article(d, "2026-05-13-B073W9V2WB", None)
            # Sidecars / non-conforming slugs that must be filtered out:
            with open(os.path.join(d, "not-a-slug.json"), "w", encoding="utf-8") as f:
                f.write("{}")
            with open(os.path.join(d, "2026-05-12-B0CQY911ZP.enrichment.json"), "w", encoding="utf-8") as f:
                f.write("{}")
            with open(os.path.join(d, "2026-05-12-B0CQY911ZP.seo.json"), "w", encoding="utf-8") as f:
                f.write("{}")

            got = srt.collect_candidates(d)
            asins = sorted(c["asin"] for c in got)
            self.assertEqual(asins, ["B00I7JXEEA", "B073W9V2WB", "B0CQY911ZP"])

            # #4826 項目4: 候補レコードに score / passed は載らなくなった。
            by_asin = {c["asin"]: c for c in got}
            self.assertEqual(sorted(by_asin["B00I7JXEEA"]),
                             ["asin", "date", "ref_sites", "slug", "tier"])
            # date の無い最小の JSON は legacy 扱い = sources_v5 の対象外
            self.assertIsNone(by_asin["B00I7JXEEA"]["ref_sites"])
            self.assertEqual(by_asin["B00I7JXEEA"]["tier"], srt._TIER_REST)

    def test_ref_sites_counts_referenced_non_sales_sites(self) -> None:
        """navi-brain#92: 本文から参照された非販売の出典をサイトで数える。"""
        with tempfile.TemporaryDirectory() as d:
            def write(slug, data):
                with open(os.path.join(d, f"{slug}.json"), "w", encoding="utf-8") as f:
                    json.dump({"slug": slug, "date": slug[:10], **data}, f)
            write("2026-09-01-B0AAAAAAAA", {
                "sources": [{"id": "s1", "url": "https://www.amazon.co.jp/dp/B0AAAAAAAA/"},
                            {"id": "s2", "url": "https://example.org/a"}],
                "claims": [{"text": "x", "supporting_source_ids": ["s1"]}],
            })  # 参照は販売ページだけ → 0
            write("2026-09-01-B0BBBBBBBB", {
                "sources": [{"id": "s1", "url": "https://example.org/a"},
                            {"id": "s2", "url": "https://example.net/b"}],
                "claims": [{"text": "x", "supporting_source_ids": ["s1", "s2"]}],
            })  # 2
            write("2026-09-01-B0CCCCCCCC", {"title": "sources 欄なし"})
            got = {c["asin"]: c["ref_sites"] for c in srt.collect_candidates(d)}
            # #4828: sources 欄の無い v5 記事は gate で不合格なので、出典 0 件として数える
            self.assertEqual(got, {"B0AAAAAAAA": 0, "B0BBBBBBBB": 2, "B0CCCCCCCC": 0})

    def test_duplicate_asin_kept_once(self) -> None:
        """Two article files referencing the same ASIN: only the earlier one is kept."""
        with tempfile.TemporaryDirectory() as d:
            _write_article(d, "2026-05-11-B00I7JXEEA", {"total_score": 80, "passed": False})
            _write_article(d, "2026-05-20-B00I7JXEEA", {"total_score": 95, "passed": True})
            got = srt.collect_candidates(d)
            self.assertEqual(len(got), 1)
            self.assertEqual(got[0]["slug"], "2026-05-11-B00I7JXEEA")


class SelectTest(unittest.TestCase):
    def test_score_does_not_affect_order(self) -> None:
        """total_score は順序に影響しない (2026-08-09 に順序キーから外した)。

        旧実装は「sidecar 欠落 = score None → -1 で最優先」だったが、sidecar は
        2026-05-28 を最後に生成が止まっており、実際に並べていたのは品質ではなく
        sidecar 生成が止まった日だった。sidecar を持つ最古の 233 件が、より新しい
        1,669 件の後ろへ回されていた。
        """
        candidates = [
            {"slug": "2026-05-12-B0AAAAAAAA", "asin": "B0AAAAAAAA", "date": "2026-05-12", "score": 98, "passed": True},
            {"slug": "2026-05-20-B0BBBBBBBB", "asin": "B0BBBBBBBB", "date": "2026-05-20", "score": None, "passed": None},
            {"slug": "2026-05-11-B0CCCCCCCC", "asin": "B0CCCCCCCC", "date": "2026-05-11", "score": 50, "passed": False},
        ]
        picked, _ = srt.select(candidates, excluded=set(), limit=10, generatable=lambda a: True)
        self.assertEqual([c["asin"] for c in picked], ["B0CCCCCCCC", "B0AAAAAAAA", "B0BBBBBBBB"])

    def test_pre_v7_outranks_post_v7_even_when_newer_has_no_sidecar(self) -> None:
        """v7 施行日より前の記事が先。新しい記事は sidecar が無くても後回し。"""
        candidates = [
            {"slug": "2026-08-01-B0AAAAAAAA", "asin": "B0AAAAAAAA", "date": "2026-08-01", "score": None, "passed": None},
            {"slug": "2026-07-16-B0BBBBBBBB", "asin": "B0BBBBBBBB", "date": "2026-07-16", "score": None, "passed": None},
            {"slug": "2026-05-14-B0CCCCCCCC", "asin": "B0CCCCCCCC", "date": "2026-05-14", "score": 97, "passed": True},
        ]
        picked, _ = srt.select(candidates, excluded=set(), limit=10, generatable=lambda a: True)
        # 2026-07-16 は施行日ちょうど = post_v7 (quality_gate._how_to_choose_enforced と同じ境界)
        self.assertEqual([c["asin"] for c in picked], ["B0CCCCCCCC", "B0BBBBBBBB", "B0AAAAAAAA"])

    def test_source_tiers_outrank_pre_v7(self) -> None:
        """navi-brain#92 手順 5: 出典の tier (0 → 1 → 2) が pre-v7 より先。tier 3 は従来の順序。"""
        candidates = [
            {"slug": "2026-05-14-B0AAAAAAAA", "asin": "B0AAAAAAAA", "date": "2026-05-14", "tier": 3},
            {"slug": "2026-09-01-B0BBBBBBBB", "asin": "B0BBBBBBBB", "date": "2026-09-01", "tier": 2},
            {"slug": "2026-05-12-B0CCCCCCCC", "asin": "B0CCCCCCCC", "date": "2026-05-12"},
            {"slug": "2026-08-01-B0DDDDDDDD", "asin": "B0DDDDDDDD", "date": "2026-08-01", "tier": 1},
            {"slug": "2026-09-01-B0EEEEEEEE", "asin": "B0EEEEEEEE", "date": "2026-09-01", "tier": 0},
        ]
        picked, _ = srt.select(candidates, excluded=set(), limit=10, generatable=lambda a: True)
        self.assertEqual([c["asin"] for c in picked],
                         ["B0EEEEEEEE", "B0DDDDDDDD", "B0BBBBBBBB", "B0CCCCCCCC", "B0AAAAAAAA"])


class SourceOutlookTest(unittest.TestCase):
    """navi-brain#92: 書き直せば出典が足りる見込みがある記事だけを優先する。"""

    # 施行日前の救済で gate に合格している記事として扱う (tier 0〜2 の判定だけを見る)。
    # 今の gate で不合格の記事は GateFailOutlookTest
    GATE_PASSES = True

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.d = self._tmp.name
        self.per_asin = os.path.join(self.d, "per_asin")
        if self.GATE_PASSES:
            p = mock.patch.object(srt, "check_sources_v5",
                                  return_value=mock.Mock(passed=True))
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _article(self, asin, sources, refs, date="2026-09-01"):
        path = os.path.join(self.d, f"{date}-{asin}.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"slug": f"{date}-{asin}", "date": date, "sources": sources,
                       "claims": [{"text": "x", "supporting_source_ids": refs}]}, f)
        return path

    def _third_party(self, asin, hosts, fetched_at):
        d = os.path.join(self.per_asin, asin)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "third_party_sources.json"), "w", encoding="utf-8") as f:
            json.dump({"fetched_at": fetched_at,
                       "sources": [{"url": f"https://{h}/x", "host": h} for h in hosts]}, f)

    def _outlook(self, path, asin, date="2026-09-01"):
        return srt._source_outlook(path, asin, date, per_asin=self.per_asin)

    def test_unreferenced_sources_in_hand_is_tier_by_ref(self) -> None:
        # 前の記事が非販売を 2 サイト持っている (参照は 1 つだけ) → 参照を付ければ足りる
        path = self._article("B0AAAAAAAA", [
            {"id": "s1", "url": "https://example.org/a"},
            {"id": "s2", "url": "https://example.net/b"}], ["s1"])
        self.assertEqual(self._outlook(path, "B0AAAAAAAA"), (1, 1))

    def test_material_collected_after_article_is_gain(self) -> None:
        path = self._article("B0BBBBBBBB", [
            {"id": "s1", "url": "https://www.amazon.co.jp/dp/B0BBBBBBBB/"}], ["s1"])
        self._third_party("B0BBBBBBBB", ["a.example", "b.example"], "2026-09-15T00:00:00+00:00")
        self.assertEqual(self._outlook(path, "B0BBBBBBBB"), (0, 0))

    def test_empty_collection_after_article_is_not_new_material(self) -> None:
        # 書いた後に取り直したが候補は空振り。news 等で 2 に届いても「増えた」ではない
        path = self._article("B0GGGGGGGG", [
            {"id": "s1", "url": "https://www.amazon.co.jp/dp/B0GGGGGGGG/"}], ["s1"])
        self._third_party("B0GGGGGGGG", [], "2026-09-15T00:00:00+00:00")
        news = os.path.join(self.per_asin, "B0GGGGGGGG", "news.json")
        with open(news, "w", encoding="utf-8") as f:
            json.dump([{"title": "記事 - 媒体A"}, {"title": "記事 - 媒体B"}], f)
        self.assertEqual(self._outlook(path, "B0GGGGGGGG"), (0, srt._TIER_REST))

    def test_material_already_there_at_write_time_is_not_prioritised(self) -> None:
        # 前回の生成にも同じ材料があった → 書き直しても同じ結果。優先しない
        path = self._article("B0CCCCCCCC", [
            {"id": "s1", "url": "https://www.amazon.co.jp/dp/B0CCCCCCCC/"}], ["s1"])
        self._third_party("B0CCCCCCCC", ["a.example", "b.example"], "2026-08-01T00:00:00+00:00")
        self.assertEqual(self._outlook(path, "B0CCCCCCCC"), (0, srt._TIER_REST))

    def test_never_collected_zero_site_is_tier2_but_one_site_is_not(self) -> None:
        path = self._article("B0DDDDDDDD", [
            {"id": "s1", "url": "https://www.amazon.co.jp/dp/B0DDDDDDDD/"}], ["s1"])
        self.assertEqual(self._outlook(path, "B0DDDDDDDD"), (0, 2))
        path = self._article("B0EEEEEEEE", [
            {"id": "s1", "url": "https://example.org/a"}], ["s1"])
        self.assertEqual(self._outlook(path, "B0EEEEEEEE"), (1, srt._TIER_REST))

    def test_supported_article_is_rest(self) -> None:
        path = self._article("B0FFFFFFFF", [
            {"id": "s1", "url": "https://example.org/a"},
            {"id": "s2", "url": "https://example.net/b"}], ["s1", "s2"])
        self.assertEqual(self._outlook(path, "B0FFFFFFFF"), (2, srt._TIER_REST))

    def test_same_generation_tie_broken_by_date(self) -> None:
        candidates = [
            {"slug": "2026-05-20-B0AAAAAAAA", "asin": "B0AAAAAAAA", "date": "2026-05-20", "score": 80, "passed": False},
            {"slug": "2026-05-11-B0BBBBBBBB", "asin": "B0BBBBBBBB", "date": "2026-05-11", "score": 80, "passed": False},
            {"slug": "2026-05-15-B0CCCCCCCC", "asin": "B0CCCCCCCC", "date": "2026-05-15", "score": 80, "passed": False},
        ]
        picked, _ = srt.select(candidates, excluded=set(), limit=10, generatable=lambda a: True)
        self.assertEqual([c["asin"] for c in picked], ["B0BBBBBBBB", "B0CCCCCCCC", "B0AAAAAAAA"])

    def test_undated_candidate_is_treated_as_post_v7(self) -> None:
        """日付不明は安全側 (post_v7 = 後回し)。優先枠を不明な候補に食わせない。"""
        candidates = [
            {"slug": "bogus", "asin": "B0AAAAAAAA", "date": "", "score": None, "passed": None},
            {"slug": "2026-06-01-B0BBBBBBBB", "asin": "B0BBBBBBBB", "date": "2026-06-01", "score": None, "passed": None},
        ]
        picked, _ = srt.select(candidates, excluded=set(), limit=10, generatable=lambda a: True)
        self.assertEqual([c["asin"] for c in picked], ["B0BBBBBBBB", "B0AAAAAAAA"])

    def test_exclude_filters_asin(self) -> None:
        candidates = [
            {"slug": "2026-05-12-B0AAAAAAAA", "asin": "B0AAAAAAAA", "date": "2026-05-12", "score": 50, "passed": False},
            {"slug": "2026-05-13-B0BBBBBBBB", "asin": "B0BBBBBBBB", "date": "2026-05-13", "score": 60, "passed": False},
        ]
        picked, _ = srt.select(candidates, excluded={"B0AAAAAAAA"}, limit=10, generatable=lambda a: True)
        self.assertEqual([c["asin"] for c in picked], ["B0BBBBBBBB"])

    def test_limit_caps_output(self) -> None:
        candidates = [
            {"slug": f"2026-05-{i:02d}-B0{i:08d}", "asin": f"B0{i:08d}", "date": f"2026-05-{i:02d}", "score": 50, "passed": False}
            for i in range(1, 11)
        ]
        picked, _ = srt.select(candidates, excluded=set(), limit=3, generatable=lambda a: True)
        self.assertEqual(len(picked), 3)

    def test_limit_zero_returns_empty(self) -> None:
        candidates = [{"slug": "2026-05-12-B0AAAAAAAA", "asin": "B0AAAAAAAA", "date": "2026-05-12", "score": 50, "passed": False}]
        self.assertEqual(
            srt.select(candidates, excluded=set(), limit=0, generatable=lambda a: True),
            ([], []),
        )


class GateFailOutlookTest(unittest.TestCase):
    """#4828: 今の sources_v5 で不合格で、書き直せば通る見込みがある記事を最優先にする。

    週次 census で不合格のまま何週も残っていた記事 (自己引用・sources 欄なし) が、
    選定では tier 3 にいて書き直しが回ってこなかった。gate は本物 (mock しない) を使う。
    """

    DATE = "2026-11-01"  # SOURCES_REF_ENFORCE_FROM より後 = 旧条件の救済なし

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.d = self._tmp.name
        self.per_asin = os.path.join(self.d, "per_asin")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _write(self, asin, body):
        path = os.path.join(self.d, f"{self.DATE}-{asin}.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"slug": f"{self.DATE}-{asin}", "date": self.DATE, **body}, f)
        return path

    def _outlook(self, path, asin):
        return srt._source_outlook(path, asin, self.DATE, per_asin=self.per_asin)

    def test_self_citation_with_other_material_is_gate_fail_tier(self) -> None:
        # navi.omcha.jp を除いても非販売 2 サイトある = 自己引用を外して書き直せば通る
        path = self._write("B0AAAAAAAA", {
            "sources": [{"id": "s1", "url": "https://example.org/a"},
                        {"id": "s2", "url": "https://example.net/b"},
                        {"id": "s3", "url": "https://navi.omcha.jp/products/b0zzzzzzzz/"}],
            "claims": [{"text": "x", "supporting_source_ids": ["s1", "s2", "s3"]}],
        })
        self.assertFalse(srt.check_sources_v5(json.load(open(path, encoding="utf-8"))).passed)
        self.assertEqual(self._outlook(path, "B0AAAAAAAA"), (2, srt._TIER_GATE_FAIL))

    def test_self_citation_is_not_counted_as_a_site(self) -> None:
        # 以前は navi.omcha.jp を 1 サイトと数え、2 サイトで「足りている」(tier 3) 扱いだった。
        # 除くと 1 サイトで材料も無い → 書き直しても同じ結果なので優先しない
        path = self._write("B0BBBBBBBB", {
            "sources": [{"id": "s1", "url": "https://example.org/a"},
                        {"id": "s2", "url": "https://navi.omcha.jp/products/b0zzzzzzzz/"}],
            "claims": [{"text": "x", "supporting_source_ids": ["s1", "s2"]}],
        })
        self.assertEqual(self._outlook(path, "B0BBBBBBBB"), (1, srt._TIER_REST))

    def test_missing_sources_never_collected_is_gate_fail_tier(self) -> None:
        path = self._write("B0CCCCCCCC", {"claims": []})
        self.assertEqual(self._outlook(path, "B0CCCCCCCC"), (0, srt._TIER_GATE_FAIL))

    def test_post_enforce_one_site_with_material_in_hand(self) -> None:
        path = self._write("B0DDDDDDDD", {
            "sources": [{"id": "s1", "url": "https://example.org/a"},
                        {"id": "s2", "url": "https://example.net/b"}],
            "claims": [{"text": "x", "supporting_source_ids": ["s1"]}],
        })
        self.assertEqual(self._outlook(path, "B0DDDDDDDD"), (1, srt._TIER_GATE_FAIL))

    def test_failing_without_material_stays_rest(self) -> None:
        # 不合格でも材料が増えていなければ優先しない (navi-brain#92 の判断を変えない)
        path = self._write("B0EEEEEEEE", {
            "sources": [{"id": "s1", "url": "https://www.amazon.co.jp/dp/B0EEEEEEEE/"}],
            "claims": [{"text": "x", "supporting_source_ids": ["s1"]}],
        })
        d = os.path.join(self.per_asin, "B0EEEEEEEE")
        os.makedirs(d)
        with open(os.path.join(d, "third_party_sources.json"), "w", encoding="utf-8") as f:
            json.dump({"fetched_at": "2026-10-01T00:00:00+00:00", "sources": []}, f)
        self.assertEqual(self._outlook(path, "B0EEEEEEEE"), (0, srt._TIER_REST))

    def test_grandfathered_article_keeps_old_tier(self) -> None:
        # 施行日前で旧条件 (合計 5 件・非販売 2 件) により合格する記事は、本物の gate でも
        # 従来どおり参照数の tier (ここでは 1)。tier -1 にはしない
        date = "2026-09-01"
        path = os.path.join(self.d, f"{date}-B0FFFFFFFF.json")
        srcs = [{"id": f"s{i}", "url": f"https://site{i}.example/a"} for i in range(5)]
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"slug": f"{date}-B0FFFFFFFF", "date": date, "sources": srcs,
                       "claims": [{"text": "x", "supporting_source_ids": ["s0"]}]}, f)
        self.assertTrue(srt.check_sources_v5(json.load(open(path, encoding="utf-8"))).passed)
        self.assertEqual(srt._source_outlook(path, "B0FFFFFFFF", date, per_asin=self.per_asin),
                         (1, 1))

    def test_null_sources_is_treated_like_missing(self) -> None:
        path = self._write("B0GGGGGGGG", {"sources": None, "claims": []})
        self.assertEqual(self._outlook(path, "B0GGGGGGGG"), (0, srt._TIER_GATE_FAIL))

    def test_gate_fail_tier_outranks_tier0(self) -> None:
        candidates = [
            {"slug": "2026-05-01-B0AAAAAAAA", "asin": "B0AAAAAAAA", "date": "2026-05-01", "tier": 0},
            {"slug": "2026-10-01-B0BBBBBBBB", "asin": "B0BBBBBBBB", "date": "2026-10-01",
             "tier": srt._TIER_GATE_FAIL},
        ]
        picked, _ = srt.select(candidates, excluded=set(), limit=10, generatable=lambda a: True)
        self.assertEqual([c["asin"] for c in picked], ["B0BBBBBBBB", "B0AAAAAAAA"])


class ReadExcludeTest(unittest.TestCase):
    def test_extracts_asins_from_freeform_text(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "ex.txt")
            with open(p, "w", encoding="utf-8") as f:
                f.write("jules-lock/B0AAAAAAAA\n")
                f.write("[feat] generate B0BBBBBBBB article\n")
                f.write("no asin here\n")
                f.write("B0CCCCCCCC and B0DDDDDDDD same line\n")
            got = srt._read_exclude(p)
            self.assertEqual(got, {"B0AAAAAAAA", "B0BBBBBBBB", "B0CCCCCCCC", "B0DDDDDDDD"})

    def test_missing_file_returns_empty(self) -> None:
        self.assertEqual(srt._read_exclude("/nonexistent/path"), set())
        self.assertEqual(srt._read_exclude(""), set())


if __name__ == "__main__":
    unittest.main()


class DeferredBandTest(unittest.TestCase):
    """#5490: 生成側が defer する ASIN を選ばない。

    `03-invoke-jules` は band=zero / unfetched を生成対象から外す。選定側がそれを
    知らないと、マーカーだけが永久に残り、次の選定でも同じ ASIN がキュー先頭に
    来続ける。実測 (2026-08-18) では 11 件が band=zero のまま滞留し、最古 56 日・
    中央値 30 日だった。
    """

    def _candidates(self, *slugs: str) -> list[dict]:
        out = []
        for slug in slugs:
            date, asin = slug[:10], slug[11:]
            out.append({"slug": slug, "asin": asin, "date": date})
        return out

    def test_deferred_asins_are_skipped_and_reported(self) -> None:
        candidates = self._candidates(
            "2026-05-01-B0AAAAAAAA", "2026-05-02-B0BBBBBBBB", "2026-05-03-B0CCCCCCCC",
        )
        picked, deferred = self._select(candidates, limit=10, bad={"B0AAAAAAAA"})
        self.assertEqual([c["asin"] for c in picked], ["B0BBBBBBBB", "B0CCCCCCCC"])
        self.assertEqual(deferred, ["B0AAAAAAAA"])

    def test_deferred_do_not_consume_the_limit(self) -> None:
        """defer した分だけ後ろから繰り上がる (limit が目減りしない)。

        目減りすると「先頭が詰まっている日は 1 件も回らない」形になり、詰まりが
        そのままスループット低下になる。
        """
        candidates = self._candidates(
            "2026-05-01-B0AAAAAAAA", "2026-05-02-B0BBBBBBBB",
            "2026-05-03-B0CCCCCCCC", "2026-05-04-B0DDDDDDDD",
        )
        picked, deferred = self._select(
            candidates, limit=2, bad={"B0AAAAAAAA", "B0BBBBBBBB"},
        )
        self.assertEqual([c["asin"] for c in picked], ["B0CCCCCCCC", "B0DDDDDDDD"])
        self.assertEqual(deferred, ["B0AAAAAAAA", "B0BBBBBBBB"])

    def test_limit_stops_scanning_so_deferred_list_is_not_the_whole_corpus(self) -> None:
        """limit を満たしたらそこで止める。deferred は「見た範囲」だけを報告する。"""
        candidates = self._candidates(
            "2026-05-01-B0AAAAAAAA", "2026-05-02-B0BBBBBBBB", "2026-05-03-B0CCCCCCCC",
        )
        picked, deferred = self._select(candidates, limit=1, bad={"B0CCCCCCCC"})
        self.assertEqual([c["asin"] for c in picked], ["B0AAAAAAAA"])
        self.assertEqual(deferred, [])

    def test_all_deferred_returns_empty_pick(self) -> None:
        candidates = self._candidates("2026-05-01-B0AAAAAAAA")
        picked, deferred = self._select(candidates, limit=5, bad={"B0AAAAAAAA"})
        self.assertEqual(picked, [])
        self.assertEqual(deferred, ["B0AAAAAAAA"])

    def _select(self, candidates, *, limit, bad):
        return srt.select(
            candidates, excluded=set(), limit=limit,
            generatable=lambda a: a not in bad,
        )
