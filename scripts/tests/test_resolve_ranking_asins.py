"""resolve_ranking_asins.py の単体テスト (Issue #810 Phase 1)。

Creator API は呼ばずに FakeAPI でモックする。カバレッジ:
1. _collect_unmatched_jans: matched 済を除外し未マッチ JAN を rank 順・重複排除で抽出
2. resolve_jan_to_asin: externalIds.eans/upcs の JAN 一致で ASIN 抽出 / 不一致は ""
3. resolve_ranking_asins: resolved / unresolved / already-covered / 同 ASIN 重複の分岐
4. --limit による解決上限
5. #2818: itemNumber 優先抽出 / search_index 既定 "All" / upcs フォールバック
"""
from __future__ import annotations

import inspect
import os
import pathlib
import sys
import tempfile
import unittest

THIS_DIR = os.path.dirname(os.path.abspath(__file__))
SCRIPTS_DIR = os.path.dirname(THIS_DIR)
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import resolve_ranking_asins as rr  # noqa: E402


class FakeAPI:
    """search_items(keywords=JAN) → JAN→ASIN マップを引いて searchResult を返す。"""

    def __init__(self, jan_to_asin: dict, extra_noise: bool = True):
        self.jan_to_asin = jan_to_asin
        self.extra_noise = extra_noise
        self.calls = []

    def search_items(self, keywords=None, search_index="Toys", item_count=10,
                     item_page=1, resources=None):
        self.calls.append(keywords)
        items = []
        # 先頭に JAN 不一致のノイズ item を混ぜ、eans 照合が効くことを検証する。
        if self.extra_noise:
            items.append({
                "asin": "BNOISE0001",
                "itemInfo": {"externalIds": {"eans": {"displayValues": ["4900000000000"]}}},
            })
        asin = self.jan_to_asin.get(keywords)
        if asin:
            items.append({
                "asin": asin,
                "itemInfo": {"externalIds": {"eans": {"displayValues": [keywords]}}},
            })
        return {"searchResult": {"items": items}}


class CollectUnmatchedJansTest(unittest.TestCase):
    def test_skips_matched_and_dedups_in_rank_order(self):
        items = [
            {"rank": 1, "matched_asin": "B0EXIST", "itemCaption": "JAN 4904810000001"},
            {"rank": 2, "matched_asin": None, "title": "ブロック 4904810000002"},
            {"rank": 3, "matched_asin": None, "itemCaption": "コード 4904810000002 重複"},
            {"rank": 4, "matched_asin": None, "title": "JAN なし商品"},
            {"rank": 5, "matched_asin": None, "itemCaption": "EAN 4904810000003 です"},
        ]
        jans = rr._collect_unmatched_jans(items)
        self.assertEqual(
            jans,
            [("4904810000002", 2, "ブロック 4904810000002"),
             ("4904810000003", 5, None)],
        )


class NonTargetTitleSkipTest(unittest.TestCase):
    """navi-brain#166 F14: マスコットホルダーは照合の API に回さず、Amazon 側でも不採用。"""

    def test_collectors_skip_mascot_holder(self):
        items = [
            {"rank": 6, "matched_asin": None, "title": "ポチャッコ マスコットホルダー 4904810000009"},
            {"rank": 7, "matched_asin": None, "title": "ポムポムプリン マスコットホルダー（ふわわんフレンズ）"},
            {"rank": 8, "matched_asin": None, "title": "ポチャッコ ぬいぐるみ（ふわわんフレンズ）"},
        ]
        self.assertEqual(rr._collect_unmatched_jans(items), [])
        self.assertEqual([it["rank"] for it in rr._collect_unmatched_no_jan(items)], [8])

    def test_amazon_item_with_mascot_holder_title_is_flagged(self):
        toy = [{"id": "2189388051", "name": "ブロック", "root": "おもちゃ"}]
        item = {"asin": "B0HMK582NJ", "title": "サンリオ(SANRIO) マスコットホルダー Y2K",
                "browse_nodes": toy}
        verdict, _ = rr._genre_verdict_for_item(item)
        self.assertEqual(verdict, "flag")

    def test_raw_search_item_title_is_read_from_item_info(self):
        # searchItems の生の item にはトップレベルの title が無い (#3311 のレビュー)
        toy = [{"id": "2189388051", "name": "ブロック", "root": "おもちゃ"}]
        raw = {"asin": "B0HMK582NJ", "browse_nodes": toy,
               "itemInfo": {"title": {"displayValue": "サンリオ(SANRIO) マスコットホルダー Y2K"}}}
        self.assertEqual(rr._genre_verdict_for_item(raw)[0], "flag")
        bag = {"browseNodes": [{"id": "2131646051", "displayName": "ダンプポーチ・バッグ",
                                "ancestor": {"displayName": "ホビー"}}]}
        cloth = {"asin": "B0HRQFD71D", "browseNodeInfo": bag,
                 "itemInfo": {"title": {"displayValue": "赤ちゃんのお世話ができるビジーボード布絵本"}}}
        self.assertEqual(rr._genre_verdict_for_item(cloth)[0], "pass")


class CollectUnmatchedJansItemNumberTest(unittest.TestCase):
    def test_prefers_item_number_over_caption(self):
        # #2818 対策1: itemNumber がある場合はそちらを優先して JAN を抽出する。
        items = [
            {"rank": 1, "matched_asin": None, "itemNumber": "4904810000002",
             "itemCaption": "別の型番 4904810000001", "title": ""},
        ]
        jans = rr._collect_unmatched_jans(items)
        self.assertEqual(jans, [("4904810000002", 1, "")])


class ResolveJanToAsinTest(unittest.TestCase):
    def test_matches_via_externalids(self):
        api = FakeAPI({"4904810000002": "B0NEW002"})
        self.assertEqual(rr.resolve_jan_to_asin(api, "4904810000002"), "B0NEW002")

    def test_no_match_returns_empty(self):
        api = FakeAPI({})
        self.assertEqual(rr.resolve_jan_to_asin(api, "4904810999999"), "")

    def test_api_exception_returns_empty(self):
        class BoomAPI:
            def search_items(self, **kw):
                raise RuntimeError("boom")
        self.assertEqual(rr.resolve_jan_to_asin(BoomAPI(), "4904810000002"), "")

    def test_matches_via_upc_when_eans_absent(self):
        # #2818 対策3: UPC-A のみ登録された商品 (eans が空・upcs にだけ識別子がある) でも
        # 解決できる (_external_ids_of が eans と upcs の両方を見るため)。
        class UpcOnlyAPI:
            def search_items(self, **kw):
                return {"searchResult": {"items": [
                    {"asin": "B0UPCONLY", "itemInfo": {"externalIds": {
                        "upcs": {"displayValues": ["012345678905"]},
                    }}},
                ]}}
        self.assertEqual(rr.resolve_jan_to_asin(UpcOnlyAPI(), "012345678905"), "B0UPCONLY")

    def test_default_search_index_is_all(self):
        # #2818 対策2: Toys 固定だとベビー/ホビー等の別カテゴリ商品を取りこぼすため All に緩和。
        self.assertEqual(
            inspect.signature(rr.resolve_jan_to_asin).parameters["search_index"].default,
            "All",
        )
        self.assertEqual(
            inspect.signature(rr.resolve_ranking_asins).parameters["search_index"].default,
            "All",
        )


class ResolveRankingAsinsTest(unittest.TestCase):
    def setUp(self):
        self.items = [
            {"rank": 1, "matched_asin": None, "title": "A 4904810000010"},
            {"rank": 2, "matched_asin": None, "title": "B 4904810000020"},
            {"rank": 3, "matched_asin": None, "title": "C 4904810000030"},
        ]

    def test_resolved_unresolved_and_covered_split(self):
        api = FakeAPI({
            "4904810000010": "B0NEW010",   # 新規
            "4904810000020": "B0COVERED",  # 既 covered → skip
            # 4904810000030 はマップ外 → unresolved
        })
        covered = {"B0COVERED"}
        m = rr.resolve_ranking_asins(self.items, api, covered, sleep=0)
        self.assertEqual(m["new_asins"], ["B0NEW010"])
        self.assertEqual([r["jan"] for r in m["unresolved"]], ["4904810000030"])
        self.assertEqual([s["asin"] for s in m["skipped_already_covered"]], ["B0COVERED"])
        self.assertEqual(m["input_unmatched_jans"], 3)

    def test_covered_match_is_case_insensitive(self):
        api = FakeAPI({"4904810000010": "b0new010"})
        m = rr.resolve_ranking_asins(self.items[:1], api, {"B0NEW010"}, sleep=0)
        self.assertEqual(m["new_asins"], [])
        self.assertEqual(len(m["skipped_already_covered"]), 1)

    def test_same_asin_from_two_jans_dedups(self):
        items = [
            {"rank": 1, "matched_asin": None, "title": "A 4904810000010"},
            {"rank": 2, "matched_asin": None, "title": "B 4904810000020"},
        ]
        api = FakeAPI({"4904810000010": "B0SAME", "4904810000020": "B0SAME"})
        m = rr.resolve_ranking_asins(items, api, set(), sleep=0)
        self.assertEqual(m["new_asins"], ["B0SAME"])

    def test_limit_caps_resolution(self):
        api = FakeAPI({
            "4904810000010": "B0NEW010",
            "4904810000020": "B0NEW020",
            "4904810000030": "B0NEW030",
        })
        m = rr.resolve_ranking_asins(self.items, api, set(), limit=1, sleep=0)
        self.assertEqual(m["input_unmatched_jans"], 1)
        self.assertEqual(m["new_asins"], ["B0NEW010"])
        self.assertEqual(api.calls, ["4904810000010"])

    def test_limit_reports_pre_limit_candidate_count(self):
        # #2818 対策0: --limit で切り詰める前の候補プール総数 (3件) を
        # input_unmatched_jans (切り詰め後=1件) と区別して manifest に残す。
        # 旧実装は candidates_before_limit が無く、smoke run (--limit 1) の
        # ログから「候補は1件しか無かった」と誤読される事故があった。
        api = FakeAPI({"4904810000010": "B0NEW010"})
        m = rr.resolve_ranking_asins(self.items, api, set(), limit=1, sleep=0)
        self.assertEqual(m["jan_candidates_before_limit"], 3)
        self.assertEqual(m["input_unmatched_jans"], 1)

    def test_no_limit_pre_and_post_counts_match(self):
        api = FakeAPI({})
        m = rr.resolve_ranking_asins(self.items, api, set(), limit=0, sleep=0)
        self.assertEqual(m["jan_candidates_before_limit"], 3)
        self.assertEqual(m["input_unmatched_jans"], 3)


class LoadCoveredAsinsTest(unittest.TestCase):
    def test_articles_suffix_and_per_asin_dirs(self):
        with tempfile.TemporaryDirectory() as td:
            adir = pathlib.Path(td) / "articles"
            adir.mkdir()
            (adir / "2026-05-26-B01MUBACGI.json").write_text("{}", encoding="utf-8")
            (adir / "2026-05-26-4910762175.json").write_text("{}", encoding="utf-8")  # ISBN-10
            (adir / "2026-05-26-B01MUBACGI.quality.json").write_text("{}", encoding="utf-8")  # 除外
            (adir / "notes.json").write_text("{}", encoding="utf-8")  # ASIN サフィックス無し
            proot = pathlib.Path(td) / "per_asin"
            (proot / "B0NEWSNAP1").mkdir(parents=True)
            covered = rr._load_covered_asins(str(adir), str(proot))
            self.assertEqual(covered, {"B01MUBACGI", "4910762175", "B0NEWSNAP1"})

    def test_missing_dirs_return_empty(self):
        self.assertEqual(rr._load_covered_asins("/no/such/a", "/no/such/p"), set())

    def test_article_asins_excludes_per_asin(self):
        # #810 Phase 1.5: article-only set は per_asin を含まない (pool prune の正しさ)。
        with tempfile.TemporaryDirectory() as td:
            adir = pathlib.Path(td) / "articles"
            adir.mkdir()
            (adir / "2026-05-26-B01MUBACGI.json").write_text("{}", encoding="utf-8")
            proot = pathlib.Path(td) / "per_asin"
            (proot / "B0RANKING1").mkdir(parents=True)
            self.assertEqual(rr._load_article_asins(str(adir)), {"B01MUBACGI"})
            self.assertEqual(rr._load_per_asin_asins(str(proot)), {"B0RANKING1"})
            # union は両方 (resolve step の skip 判定はこちらを使う)
            self.assertEqual(
                rr._load_covered_asins(str(adir), str(proot)),
                {"B01MUBACGI", "B0RANKING1"},
            )


class SearchPoolMiningTest(unittest.TestCase):
    """#810 Phase 2: ランキング + 楽天 Search items を混ぜた JAN mining。

    Search items は matched_asin を持たない (= 全件候補) ので、ランキングが
    マッチ済でも Search 側の JAN から新規 ASIN を解決できることを検証する。
    main() が ranking_items + search_items を concat して resolve に渡す挙動を、
    その concat 済リストを直接 resolve_ranking_asins に与えて再現する。
    """

    def test_search_item_jan_resolves_when_ranking_matched(self):
        ranking = [
            # ランキングは既存記事にマッチ済 → JAN mining から除外される
            {"rank": 1, "matched_asin": "B0EXIST001", "title": "既存 4904810000010"},
        ]
        search = [
            # Search item は matched_asin 無し → 候補。itemCaption に JAN。
            {"title": "新作ブロック", "itemCaption": "型番 JAN 4904810000099 知育",
             "source": "Rakuten"},
        ]
        api = FakeAPI({"4904810000099": "B0SEARCH99"})
        m = rr.resolve_ranking_asins(ranking + search, api, set(), sleep=0)
        self.assertEqual(m["new_asins"], ["B0SEARCH99"])
        self.assertEqual(m["input_unmatched_jans"], 1)

    def test_same_jan_in_ranking_and_search_dedups(self):
        # 同 JAN がランキング(未マッチ)と Search の双方にあっても 1 回だけ解決。
        ranking = [{"rank": 2, "matched_asin": None, "title": "A 4904810000020"}]
        search = [{"title": "A 別出品", "itemCaption": "4904810000020", "source": "Rakuten"}]
        api = FakeAPI({"4904810000020": "B0DUP00020"})
        m = rr.resolve_ranking_asins(ranking + search, api, set(), sleep=0)
        self.assertEqual(m["new_asins"], ["B0DUP00020"])
        self.assertEqual(m["input_unmatched_jans"], 1)
        self.assertEqual(api.calls, ["4904810000020"])  # 1 回だけ

    def test_isbn_asin_is_not_resolved(self):
        # 書籍は JAN 一致でも ISBN-10 ASIN に解決される。03 が pick しないので
        # new_asins (= CSV backfill / pool) に載せず、manifest の skipped_non_b0 に残す。
        ranking = [{"rank": 3, "matched_asin": None, "title": "英語絵本 4904810000037"}]
        api = FakeAPI({"4904810000037": "9813379227"})
        m = rr.resolve_ranking_asins(ranking, api, set(), sleep=0)
        self.assertEqual(m["new_asins"], [])
        self.assertEqual([e["asin"] for e in m["skipped_non_b0"]], ["9813379227"])


class UpdateRankingPoolTest(unittest.TestCase):
    # ASIN は 03-invoke-jules の候補 regex (B0 + 8 桁) に合わせて 10 文字にする
    def test_appends_new_and_dedups_preserving_order(self):
        pool = rr.update_ranking_pool(["B0OLD00001", "B0OLD00002"], ["B0NEW00003", "B0OLD00001"], set())
        # B0OLD00001 は既存なので重複追加されない、順序は既存→新規
        self.assertEqual(pool, ["B0OLD00001", "B0OLD00002", "B0NEW00003"])

    def test_prunes_article_covered_only(self):
        # B0OLD00001 が記事化された → pool から除く。per_asin 済でも article でなければ残す。
        pool = rr.update_ranking_pool(["B0OLD00001", "B0OLD00002"], [], {"B0OLD00001"})
        self.assertEqual(pool, ["B0OLD00002"])

    def test_prune_is_case_insensitive(self):
        pool = rr.update_ranking_pool(["b0old00001"], [], {"B0OLD00001"})
        self.assertEqual(pool, [])

    def test_skips_blank_and_non_str(self):
        pool = rr.update_ranking_pool(["B0OK000001", "", None, "  "], [123, "B0OK000002"], set())
        self.assertEqual(pool, ["B0OK000001", "B0OK000002"])

    def test_drops_isbn_already_in_pool(self):
        # 9/19 から居座っていた ISBN-10 は記事化 prune の経路が無いので、ここで落とす
        pool = rr.update_ranking_pool(
            ["9813379227", "133864498X", "B0HC1GGTZC"], ["4865391266", "B0HH8BB479"], set())
        self.assertEqual(pool, ["B0HC1GGTZC", "B0HH8BB479"])

    def test_resolved_then_covered_lifecycle(self):
        # Run 1: resolve B0X → pool=[B0X]。Run 2: B0X 記事化 → pool=[]。
        p1 = rr.update_ranking_pool([], ["B0X0000001"], set())
        self.assertEqual(p1, ["B0X0000001"])
        p2 = rr.update_ranking_pool(p1, [], {"B0X0000001"})
        self.assertEqual(p2, [])


# --------------------------------------------------------------------------
# #2818 対策4c (title fuzzy) + #3332 N5-V1 (vision ゲート)
# --------------------------------------------------------------------------

def _fuzzy_candidate(asin, title, price, image="https://amazon/img.jpg"):
    """Creator API searchItems 応答 item の最小構造を組み立てるヘルパ。"""
    return {
        "asin": asin,
        "itemInfo": {"title": {"displayValue": title}},
        "offersV2": {"listings": [{"price": {"money": {"amount": price}}}]},
        "images": {"primary": {"large": {"url": image}}},
    }


class FakeFuzzyAPI:
    """search_items(keywords=正規化タイトル) → 固定の候補リストを返す (title fuzzy 用)。

    ``candidates`` は「検索クエリの部分文字列 → 候補 item リスト」のマップ。実際の
    ``_normalize_title_for_search`` を通した後のクエリに対し、キーが含まれていれば
    そのリストを返す (楽天タイトルの装飾除去を経ても引けることを検証するため)。
    """

    def __init__(self, candidates: dict):
        self.candidates = candidates
        self.calls = []

    def search_items(self, keywords=None, search_index="All", item_count=10,
                     item_page=1, resources=None):
        self.calls.append(keywords)
        for key, items in self.candidates.items():
            if key in (keywords or ""):
                return {"searchResult": {"items": items}}
        return {"searchResult": {"items": []}}


class FakeVisionClient:
    """URL ペア → 類似度を固定で返すモック (image_similarity 経由で使う)。"""

    def __init__(self, url_to_vector):
        self.url_to_vector = url_to_vector

    def embed_images(self, image_urls):
        return [self.url_to_vector.get(u) for u in image_urls]


class NormalizeTitleTest(unittest.TestCase):
    def test_strips_decorations_and_truncates(self):
        title = "【送料無料】レゴ (LEGO) デュプロ 10913 基礎ブロック"
        out = rr._normalize_title_for_search(title)
        self.assertNotIn("【", out)
        self.assertNotIn("(", out)
        self.assertIn("レゴ", out)
        self.assertIn("10913", out)

    def test_empty_returns_empty(self):
        self.assertEqual(rr._normalize_title_for_search(""), "")


class ModelTokensTest(unittest.TestCase):
    def test_extracts_only_digit_bearing_tokens(self):
        # "LEGO" (純アルファベット) は落ち、数字を含む型番トークンだけ残る。
        self.assertEqual(rr._extract_model_tokens("LEGO 10913 N700 ab abc"), {"10913", "N700"})

    def test_pure_alpha_tokens_excluded(self):
        self.assertEqual(rr._extract_model_tokens("DUPLO CLASSIC"), set())

    def test_none_returns_empty(self):
        self.assertEqual(rr._extract_model_tokens(""), set())


class EvaluateTitleFuzzyCandidateTest(unittest.TestCase):
    def test_all_guardrails_pass(self):
        cand = _fuzzy_candidate("B0LEGO0001", "レゴ LEGO デュプロ 10913", 3000)
        evald = rr.evaluate_title_fuzzy_candidate(
            "レゴ LEGO デュプロ 10913 基礎ブロックセット", 3200, cand
        )
        self.assertTrue(evald["passed_guardrails"])
        self.assertTrue(evald["brand_match"])
        self.assertTrue(evald["model_token_match"])
        self.assertTrue(evald["price_ok"])
        self.assertIn("10913", evald["common_tokens"])

    def test_brand_mismatch_fails(self):
        # 候補が別ブランド (タカラトミー) → brand_match False → 不採用。
        cand = _fuzzy_candidate("B0OTHER001", "タカラトミー プラレール 10913", 3000)
        evald = rr.evaluate_title_fuzzy_candidate("レゴ LEGO デュプロ 10913", 3000, cand)
        self.assertFalse(evald["brand_match"])
        self.assertFalse(evald["passed_guardrails"])

    def test_model_token_mismatch_fails(self):
        cand = _fuzzy_candidate("B0LEGO0002", "レゴ LEGO クラシック 99999", 3000)
        evald = rr.evaluate_title_fuzzy_candidate("レゴ LEGO デュプロ 10913", 3000, cand)
        self.assertTrue(evald["brand_match"])
        self.assertFalse(evald["model_token_match"])
        self.assertFalse(evald["passed_guardrails"])

    def test_price_out_of_band_fails(self):
        # 楽天 3000 円に対し候補 10000 円 (+233%) は ±40% 外 → price_ok False。
        cand = _fuzzy_candidate("B0LEGO0003", "レゴ LEGO デュプロ 10913", 10000)
        evald = rr.evaluate_title_fuzzy_candidate("レゴ LEGO デュプロ 10913", 3000, cand)
        self.assertFalse(evald["price_ok"])
        self.assertFalse(evald["passed_guardrails"])

    def test_missing_price_fails_closed(self):
        cand = _fuzzy_candidate("B0LEGO0004", "レゴ LEGO デュプロ 10913", 0)
        evald = rr.evaluate_title_fuzzy_candidate("レゴ LEGO デュプロ 10913", 0, cand)
        self.assertFalse(evald["price_ok"])
        self.assertFalse(evald["passed_guardrails"])

    def test_unknown_brand_both_sides_fails(self):
        # 双方 unknown ブランドでは brand_match を成立させない (誤マッチ防止)。
        cand = _fuzzy_candidate("B0NOBRAND1", "謎の知育玩具 ABCD1234", 3000)
        evald = rr.evaluate_title_fuzzy_candidate("別の謎おもちゃ ABCD1234", 3000, cand)
        self.assertFalse(evald["brand_match"])
        self.assertFalse(evald["passed_guardrails"])


class SpecMatchTest(unittest.TestCase):
    """#9819: 型番の無い正規品 (ストライダー) を仕様トークンで見分ける。"""

    R14X = "【楽天1位連続受賞】 ストライダー14x 14インチ 安心2年保証 キックバイク 3歳 4歳"
    RSPORT = "【楽天1位連続受賞】 【2026年限定カラー】 ストライダー スポーツモデル 12インチ MOSS モス 2年保証"
    RROCK = "【楽天1位連続受賞】 ロッキングストライダー スポーツモデル 12インチ キックバイク 0歳 1歳"
    CANDS = {
        "14x": _fuzzy_candidate("B014X00001", "ストライダー 14x (STRIDER 14x) 14インチ 車体 オレンジ 日本正規品", 29700),
        "sport": _fuzzy_candidate("B0SPORT001", "ストライダー スポーツモデル 12インチ ブルー 日本正規品", 16500),
        "rock": _fuzzy_candidate("B0ROCK0001", "ロッキングストライダー スポーツモデル (STRIDER Rocking) 12インチ レッド", 26400),
        "classic": _fuzzy_candidate("B0CLASSIC1", "ストライダー クラシックモデル 12インチ", 15000),
    }

    def _passed(self, title, price):
        return {k for k, c in self.CANDS.items()
                if rr.evaluate_title_fuzzy_candidate(title, price, c)["passed_guardrails"]}

    def test_each_listing_matches_only_its_own_model(self):
        self.assertEqual(self._passed(self.R14X, 29700), {"14x"})
        self.assertEqual(self._passed(self.RSPORT, 16940), {"sport"})
        # ロッキングとスポーツモデルは価格帯が重なる。派生名 (ロッキング〜) で分ける
        self.assertEqual(self._passed(self.RROCK, 26840), {"rock"})

    def test_year_only_token_falls_back_to_spec(self):
        evald = rr.evaluate_title_fuzzy_candidate(self.RSPORT, 16940, self.CANDS["sport"])
        self.assertFalse(evald["model_token_match"])  # 2026 は候補に無い
        self.assertTrue(evald["spec_match"])

    def test_real_model_token_is_still_required(self):
        # 型番 (10913) がある題名は、仕様トークンが揃っても型番一致を求める
        cand = _fuzzy_candidate("B0LEGO0009", "レゴ LEGO デュプロ 10920 12インチ", 3000)
        evald = rr.evaluate_title_fuzzy_candidate("レゴ LEGO デュプロ 10913 12インチ", 3000, cand)
        self.assertFalse(evald["spec_match"])
        self.assertFalse(evald["passed_guardrails"])

    def test_brand_and_price_alone_do_not_pass(self):
        # 楽天側に手がかり (サイズ・型番・〜モデル・派生名) が無ければ成立させない
        cand = _fuzzy_candidate("B0STRIDER1", "ストライダー キックバイク", 16000)
        evald = rr.evaluate_title_fuzzy_candidate("ストライダー キックバイク 子供用", 16000, cand)
        self.assertTrue(evald["brand_match"])
        self.assertFalse(evald["passed_guardrails"])

    def test_model_word_must_match_both_ways(self):
        # 楽天がモデル名を書いていなければ、候補の「スポーツモデル」は当てない
        cand = self.CANDS["sport"]
        evald = rr.evaluate_title_fuzzy_candidate("ストライダー 12インチ キックバイク", 16000, cand)
        self.assertFalse(evald["spec_match"])

    def test_agent_name_after_brand_is_not_a_variant(self):
        t = rr._spec_tokens("ストライダージャパン 公式 ストライダー14x", "ストライダー")
        self.assertEqual(t["variants"], set())
        self.assertEqual(rr._spec_tokens("ロッキングストライダー", "ストライダー")["variants"],
                         {"ロッキングストライダー"})

    def test_generic_word_containing_brand_is_not_enough(self):
        # 「マグネットキューブ」は一般名詞。メーカーの「キューブ」が語として出ていない
        # 題名どうしは、仕様トークンで照合しない (2026-10-17 dry-run で別商品に当たった)
        cand = _fuzzy_candidate("B0FMKB9FBB", "磁石ブロック 150個セット 0.8インチ マグネットキューブ 3歳以上", 3000)
        evald = rr.evaluate_title_fuzzy_candidate(
            "磁石ブロック マインクラフト風 レゴ互換 マグネットキューブ 知育玩具", 3250, cand)
        self.assertTrue(evald["brand_match"])
        self.assertFalse(evald["spec_match"])
        self.assertFalse(evald["passed_guardrails"])

    def test_brand_named_by_word_or_ascii_alias(self):
        self.assertTrue(rr._brand_named("ストライダー スポーツモデル", "ストライダー"))
        self.assertTrue(rr._brand_named("ロッキングストライダー (STRIDER) 12インチ", "ストライダー"))
        self.assertFalse(rr._brand_named("ロッキングストライダー 12インチ", "ストライダー"))
        self.assertFalse(rr._brand_named("マグネットキューブ", "キューブ"))

    def test_promo_brackets_do_not_become_codes(self):
        self.assertEqual(rr._spec_tokens("【P5倍】 ストライダー14x", "ストライダー")["codes"], {"14X"})


class CollectUnmatchedNoJanTest(unittest.TestCase):
    def test_selects_only_unmatched_without_jan(self):
        items = [
            {"rank": 1, "matched_asin": "B0EXIST", "title": "既存 4904810000001"},
            {"rank": 2, "matched_asin": None, "title": "JAN あり 4904810000002"},
            {"rank": 3, "matched_asin": None, "title": "JAN なし プール玩具"},
            {"rank": 4, "matched_asin": None, "title": ""},  # title 空 → 除外
        ]
        out = rr._collect_unmatched_no_jan(items)
        self.assertEqual([it["rank"] for it in out], [3])


class ResolveTitleFuzzyTest(unittest.TestCase):
    def setUp(self):
        # JAN 抽出不可 (数字が JAN パターンでない)・未マッチの item。
        self.items = [
            {"rank": 1, "matched_asin": None,
             "title": "レゴ LEGO デュプロ 10913 基礎ブロック", "price": 3200,
             "image": "https://rakuten/lego.jpg"},
        ]

    def test_resolves_when_guardrails_pass_shadow_mode(self):
        api = FakeFuzzyAPI({"10913": [_fuzzy_candidate("B0LEGO0001", "レゴ LEGO デュプロ 10913", 3000)]})
        m = rr.resolve_title_fuzzy(self.items, api, covered=set(), seen_asins=set(), sleep=0)
        self.assertEqual([e["asin"] for e in m["title_fuzzy_resolved"]], ["B0LEGO0001"])
        entry = m["title_fuzzy_resolved"][0]
        self.assertEqual(entry["match_method"], "title_fuzzy")
        # shadow モード (vision_client 無し) では image_sim=None でも採用される。
        self.assertIsNone(entry["image_sim"])
        self.assertTrue(entry["vision_gate_passed"])

    def test_rejects_when_no_guardrail_pass(self):
        api = FakeFuzzyAPI({"10913": [_fuzzy_candidate("B0OTHER001", "タカラトミー プラレール 10913", 3000)]})
        m = rr.resolve_title_fuzzy(self.items, api, covered=set(), seen_asins=set(), sleep=0)
        self.assertEqual(m["title_fuzzy_resolved"], [])
        self.assertEqual(m["title_fuzzy_rejected"][0]["reason"], "no_guardrail_pass")

    def test_skips_already_covered_and_seen(self):
        api = FakeFuzzyAPI({"10913": [_fuzzy_candidate("B0LEGO0001", "レゴ LEGO デュプロ 10913", 3000)]})
        m = rr.resolve_title_fuzzy(self.items, api, covered={"B0LEGO0001"}, seen_asins=set(), sleep=0)
        self.assertEqual(m["title_fuzzy_resolved"], [])

    def test_covered_asin_stops_search_and_is_kept_for_ranking_page(self):
        # #9819: 既知の ASIN が首位なら、下位の候補 (色違い等) へ進まずに止まる。
        # /ranking/ のリンクには使う (page_matches)
        items = [dict(self.items[0], itemCode="shop:10913")]
        api = FakeFuzzyAPI({"10913": [
            _fuzzy_candidate("B0LEGO0001", "レゴ LEGO デュプロ 10913", 3000),
            _fuzzy_candidate("B0LEGO0002", "レゴ LEGO デュプロ 10913 別色", 3000),
        ]})
        m = rr.resolve_title_fuzzy(items, api, covered={"B0LEGO0001"}, seen_asins=set(), sleep=0)
        self.assertEqual(m["title_fuzzy_resolved"], [])
        page = m["title_fuzzy_page_matches"]
        self.assertEqual([(e["asin"], e["reason"]) for e in page], [("B0LEGO0001", "already_covered")])
        cache = rr.title_fuzzy_page_matches(m, "2026-10-17T00:00:00+00:00")
        self.assertEqual(cache["shop:10913"]["asin"], "B0LEGO0001")
        self.assertEqual(cache["shop:10913"]["via"], "title_fuzzy")

    def test_short_spec_query_is_tried_when_long_title_finds_nothing(self):
        title = "【楽天1位連続受賞】 ストライダー14x 14インチ 安心2年保証 キックバイク キッズバイク 3歳"
        self.assertEqual(rr._spec_query(title), "ストライダー 14X 14インチ")
        items = [{"rank": 18, "matched_asin": None, "itemCode": "shop:14x", "title": title, "price": "29700"}]
        api = FakeFuzzyAPI({
            "ストライダー 14X 14インチ": [_fuzzy_candidate(
                "B014X00001", "ストライダー 14x (STRIDER 14x) 14インチ 車体 オレンジ 日本正規品", 29700)],
            "安心2年保証": [_fuzzy_candidate("B0GENERIC1", "LittleSo キックバイク 12インチ", 3638)],
        })
        m = rr.resolve_title_fuzzy(items, api, covered=set(), seen_asins=set(), sleep=0)
        self.assertEqual([e["asin"] for e in m["title_fuzzy_resolved"]], ["B014X00001"])
        self.assertEqual(len(api.calls), 2)

    def test_no_short_query_without_brand_or_spec(self):
        self.assertEqual(rr._spec_query("かみかみチキン 歯固め シリコン"), "")
        self.assertEqual(rr._spec_query("ストライダー キックバイク"), "")

    def test_string_price_from_ranking_api(self):
        # 楽天ランキング API の price は文字列。数値に直して価格ガードに使う
        items = [dict(self.items[0], price="3200")]
        api = FakeFuzzyAPI({"10913": [_fuzzy_candidate("B0LEGO0001", "レゴ LEGO デュプロ 10913", 3000)]})
        m = rr.resolve_title_fuzzy(items, api, covered=set(), seen_asins=set(), sleep=0)
        self.assertEqual([e["asin"] for e in m["title_fuzzy_resolved"]], ["B0LEGO0001"])

    def test_rejected_entry_keeps_candidate_checks(self):
        api = FakeFuzzyAPI({"10913": [_fuzzy_candidate("B0OTHER001", "タカラトミー プラレール 10913", 3000)]})
        m = rr.resolve_title_fuzzy(self.items, api, covered=set(), seen_asins=set(), sleep=0)
        cands = m["title_fuzzy_rejected"][0]["candidates"]
        self.assertEqual(cands[0]["asin"], "B0OTHER001")
        self.assertFalse(cands[0]["brand_match"])

    def test_vision_enforce_rejects_low_similarity(self):
        api = FakeFuzzyAPI({"10913": [
            _fuzzy_candidate("B0LEGO0001", "レゴ LEGO デュプロ 10913", 3000, image="https://amazon/lego.jpg")
        ]})
        # 楽天画像 ⟂ Amazon 画像 (直交) → 類似度 0.0 < 0.9 → enforce で不採用。
        vc = FakeVisionClient({
            "https://rakuten/lego.jpg": [1.0, 0.0],
            "https://amazon/lego.jpg": [0.0, 1.0],
        })
        m = rr.resolve_title_fuzzy(
            self.items, api, covered=set(), seen_asins=set(), sleep=0,
            vision_client=vc, vision_gate_mode="enforce", vision_min_score=0.9,
        )
        self.assertEqual(m["title_fuzzy_resolved"], [])
        self.assertEqual(m["title_fuzzy_rejected"][0]["reason"], "vision_gate_rejected")
        self.assertAlmostEqual(m["title_fuzzy_rejected"][0]["image_sim"], 0.0)

    def test_vision_enforce_accepts_high_similarity(self):
        api = FakeFuzzyAPI({"10913": [
            _fuzzy_candidate("B0LEGO0001", "レゴ LEGO デュプロ 10913", 3000, image="https://amazon/lego.jpg")
        ]})
        vc = FakeVisionClient({
            "https://rakuten/lego.jpg": [1.0, 0.0],
            "https://amazon/lego.jpg": [1.0, 0.0],  # 同一方向 → 類似度 1.0
        })
        m = rr.resolve_title_fuzzy(
            self.items, api, covered=set(), seen_asins=set(), sleep=0,
            vision_client=vc, vision_gate_mode="enforce", vision_min_score=0.9,
        )
        self.assertEqual([e["asin"] for e in m["title_fuzzy_resolved"]], ["B0LEGO0001"])
        self.assertAlmostEqual(m["title_fuzzy_resolved"][0]["image_sim"], 1.0)

    def test_vision_shadow_records_but_does_not_gate(self):
        # shadow モードでは低類似度でも採用し、image_sim を記録するのみ。
        api = FakeFuzzyAPI({"10913": [
            _fuzzy_candidate("B0LEGO0001", "レゴ LEGO デュプロ 10913", 3000, image="https://amazon/lego.jpg")
        ]})
        vc = FakeVisionClient({
            "https://rakuten/lego.jpg": [1.0, 0.0],
            "https://amazon/lego.jpg": [0.0, 1.0],  # 直交 = 0.0
        })
        m = rr.resolve_title_fuzzy(
            self.items, api, covered=set(), seen_asins=set(), sleep=0,
            vision_client=vc, vision_gate_mode="shadow", vision_min_score=0.9,
        )
        self.assertEqual([e["asin"] for e in m["title_fuzzy_resolved"]], ["B0LEGO0001"])
        self.assertAlmostEqual(m["title_fuzzy_resolved"][0]["image_sim"], 0.0)

    def test_limit_caps_candidates_and_records_pre_limit(self):
        items = [
            dict(self.items[0], rank=1),
            {"rank": 2, "matched_asin": None, "title": "レゴ LEGO クラシック 11717", "price": 4000},
        ]
        api = FakeFuzzyAPI({
            "10913": [_fuzzy_candidate("B0LEGO0001", "レゴ LEGO デュプロ 10913", 3000)],
            "11717": [_fuzzy_candidate("B0LEGO0002", "レゴ LEGO クラシック 11717", 4000)],
        })
        m = rr.resolve_title_fuzzy(items, api, covered=set(), seen_asins=set(), limit=1, sleep=0)
        self.assertEqual(m["title_fuzzy_candidates_before_limit"], 2)
        self.assertEqual(m["title_fuzzy_input"], 1)


class ResolveRankingAsinsTitleFuzzyIntegrationTest(unittest.TestCase):
    def test_disabled_by_default_no_title_fuzzy_key(self):
        items = [{"rank": 1, "matched_asin": None, "title": "プール玩具 大型"}]
        api = FakeAPI({})
        m = rr.resolve_ranking_asins(items, api, set(), sleep=0)
        self.assertNotIn("title_fuzzy", m)

    def test_enabled_merges_fuzzy_new_asins(self):
        # JAN あり item (JAN 経路) + JAN 無し item (fuzzy 経路) を混在させ、
        # new_asins に両方が入ることを検証する。
        items = [
            {"rank": 1, "matched_asin": None, "title": "A 4904810000010"},  # JAN
            {"rank": 2, "matched_asin": None, "title": "レゴ LEGO デュプロ 10913", "price": 3000},  # fuzzy
        ]

        class CombinedAPI:
            """JAN 検索と title fuzzy 検索を 1 つの API で両対応する。"""

            def search_items(self, keywords=None, **kw):
                if keywords == "4904810000010":
                    return {"searchResult": {"items": [
                        {"asin": "B0JAN00010", "itemInfo": {
                            "externalIds": {"eans": {"displayValues": ["4904810000010"]}}}},
                    ]}}
                if "10913" in (keywords or ""):
                    return {"searchResult": {"items": [
                        _fuzzy_candidate("B0LEGO0001", "レゴ LEGO デュプロ 10913", 3000)]}}
                return {"searchResult": {"items": []}}

        m = rr.resolve_ranking_asins(
            items, CombinedAPI(), set(), sleep=0, enable_title_fuzzy=True,
        )
        self.assertIn("title_fuzzy", m)
        self.assertIn("B0JAN00010", m["new_asins"])
        self.assertIn("B0LEGO0001", m["new_asins"])

    def test_ranking_only_skips_search_pool_items(self):
        items = [
            {"rank": 1, "matched_asin": None, "title": "レゴ LEGO デュプロ 10913", "price": 3000},
            {"matched_asin": None, "title": "レゴ LEGO クラシック 11717", "price": 4000},  # Search プール
        ]
        api = FakeFuzzyAPI({
            "10913": [_fuzzy_candidate("B0LEGO0001", "レゴ LEGO デュプロ 10913", 3000)],
            "11717": [_fuzzy_candidate("B0LEGO0002", "レゴ LEGO クラシック 11717", 4000)],
        })
        m = rr.resolve_ranking_asins(items, api, set(), sleep=0, enable_title_fuzzy=True,
                                     title_fuzzy_ranking_only=True)
        self.assertEqual(m["title_fuzzy"]["title_fuzzy_input"], 1)
        self.assertEqual(m["new_asins"], ["B0LEGO0001"])
        self.assertFalse(any("11717" in (k or "") for k in api.calls))


# --------------------------------------------------------------------------
# #2823 ジャンルゲート (解決経路版)
#
# オーナー方針 (2026-07-19): "flag" のみ不採用。"indeterminate" は必ず通す
# (fail-open)。プール・水遊びおもちゃは ALLOWED_ROOTS 内なので対象内。
# --------------------------------------------------------------------------

def _browse_nodes(node_id, name, root):
    """Creator API 応答の browseNodeInfo.browseNodes 断片 (ancestor チェーン付き)。"""
    return {"browseNodeInfo": {"browseNodes": [
        {"id": node_id, "displayName": name, "ancestor": {"displayName": root}},
    ]}}


def _jan_candidate(asin, jan, nodes=None):
    """JAN 経路の searchItems 応答 item。nodes 未指定なら browse_nodes なし。"""
    it = {
        "asin": asin,
        "itemInfo": {"externalIds": {"eans": {"displayValues": [jan]}}},
    }
    if nodes:
        it.update(nodes)
    return it


class _JanAPI:
    """JAN → 応答 item を固定で返す (browse_nodes 込みで組み立てられる)。"""

    def __init__(self, jan_to_item):
        self.jan_to_item = jan_to_item

    def search_items(self, keywords=None, **kw):
        it = self.jan_to_item.get(keywords)
        return {"searchResult": {"items": [it] if it else []}}


class GenreVerdictHelperTest(unittest.TestCase):
    def test_flag_for_non_toy_root(self):
        item = _jan_candidate("B0NG000001", "4904810000020",
                              _browse_nodes("2189588051", "シール・ステッカー", "文房具・オフィス用品"))
        self.assertEqual(rr._genre_verdict_for_item(item), ("flag", ["文房具・オフィス用品"]))

    def test_pass_for_toy_root(self):
        item = _jan_candidate("B0OK000001", "4904810000021",
                              _browse_nodes("2039115051", "ブロック", "おもちゃ"))
        self.assertEqual(rr._genre_verdict_for_item(item)[0], "pass")

    def test_missing_browse_nodes_is_indeterminate(self):
        self.assertEqual(rr._genre_verdict_for_item(_jan_candidate("B0X", "49048")),
                         ("indeterminate", []))

    def test_only_flag_is_rejected(self):
        self.assertTrue(rr._is_genre_rejected("flag"))
        self.assertFalse(rr._is_genre_rejected("pass"))
        self.assertFalse(rr._is_genre_rejected("indeterminate"))


class GenreGateJanPathTest(unittest.TestCase):
    """JAN 経路: flag は resolved/new_asins に載らず genre_gate_dropped_items へ。"""

    def _items(self):
        return [{"rank": 1, "matched_asin": None, "title": "手芸用 シール 4904810000020"}]

    def test_flag_candidate_is_dropped(self):
        api = _JanAPI({"4904810000020": _jan_candidate(
            "B0NG000001", "4904810000020",
            _browse_nodes("2189588051", "シール・ステッカー", "文房具・オフィス用品"))})
        m = rr.resolve_ranking_asins(self._items(), api, set(), sleep=0)
        self.assertEqual(m["resolved"], [])
        self.assertEqual(m["new_asins"], [])
        self.assertEqual(m["genre_gate_dropped"], 1)
        drop = m["genre_gate_dropped_items"][0]
        self.assertEqual(drop["asin"], "B0NG000001")
        self.assertEqual(drop["match_method"], "jan")
        self.assertEqual(drop["jan"], "4904810000020")
        self.assertEqual(drop["roots"], ["文房具・オフィス用品"])
        # 「解決できなかった」ではないので unresolved には混ぜない。
        self.assertEqual(m["unresolved"], [])

    def test_toy_root_candidate_is_resolved(self):
        api = _JanAPI({"4904810000020": _jan_candidate(
            "B0OK000001", "4904810000020",
            _browse_nodes("2039115051", "ブロック", "おもちゃ"))})
        m = rr.resolve_ranking_asins(self._items(), api, set(), sleep=0)
        self.assertEqual(m["new_asins"], ["B0OK000001"])
        self.assertEqual(m["genre_gate_dropped"], 0)

    def test_indeterminate_candidate_is_resolved(self):
        """browse_nodes 欠落は fail-open で必ず通す (オーナー方針の要)。"""
        api = _JanAPI({"4904810000020": _jan_candidate("B0IND00001", "4904810000020")})
        m = rr.resolve_ranking_asins(self._items(), api, set(), sleep=0)
        self.assertEqual(m["new_asins"], ["B0IND00001"])
        self.assertEqual(m["genre_gate_dropped"], 0)

    def test_pool_item_is_kept(self):
        """プール・水遊びは対象内 (おもちゃ root なので pass)。"""
        items = [{"rank": 1, "matched_asin": None, "title": "ビニールプール 4904810000030"}]
        api = _JanAPI({"4904810000030": _jan_candidate(
            "B0POOL0001", "4904810000030",
            _browse_nodes("2039116051", "水遊び・プール", "おもちゃ"))})
        m = rr.resolve_ranking_asins(items, api, set(), sleep=0)
        self.assertEqual(m["new_asins"], ["B0POOL0001"])

    def test_no_genre_gate_keeps_flagged_candidate(self):
        api = _JanAPI({"4904810000020": _jan_candidate(
            "B0NG000001", "4904810000020",
            _browse_nodes("2189588051", "シール・ステッカー", "文房具・オフィス用品"))})
        m = rr.resolve_ranking_asins(self._items(), api, set(), sleep=0,
                                     enable_genre_gate=False)
        self.assertEqual(m["new_asins"], ["B0NG000001"])
        self.assertFalse(m["genre_gate_enabled"])
        self.assertEqual(m["genre_gate_dropped"], 0)


class GenreGateTitleFuzzyPathTest(unittest.TestCase):
    """title fuzzy 経路にも同じゲートが効く (片方だけにしない)。"""

    def _items(self):
        return [{"rank": 2, "matched_asin": None,
                 "title": "レゴ LEGO デュプロ 10913", "price": 3000}]

    def _api(self, nodes=None):
        cand = _fuzzy_candidate("B0LEGO0001", "レゴ LEGO デュプロ 10913", 3000)
        if nodes:
            cand.update(nodes)
        return FakeFuzzyAPI({"10913": [cand]})

    def test_flag_candidate_is_dropped(self):
        m = rr.resolve_ranking_asins(
            self._items(), self._api(
                _browse_nodes("2189588051", "シール・ステッカー", "文房具・オフィス用品")),
            set(), sleep=0, enable_title_fuzzy=True)
        self.assertEqual(m["new_asins"], [])
        self.assertEqual(m["title_fuzzy"]["title_fuzzy_resolved"], [])
        self.assertEqual(m["genre_gate_dropped"], 1)
        self.assertEqual(m["genre_gate_dropped_items"][0]["match_method"], "title_fuzzy")

    def test_indeterminate_candidate_is_resolved(self):
        """browse_nodes を返さない候補は fuzzy 経路でも通す (fail-open)。"""
        m = rr.resolve_ranking_asins(self._items(), self._api(), set(), sleep=0,
                                     enable_title_fuzzy=True)
        self.assertEqual(m["new_asins"], ["B0LEGO0001"])
        self.assertEqual(m["genre_gate_dropped"], 0)

    def test_no_genre_gate_keeps_flagged_candidate(self):
        m = rr.resolve_ranking_asins(
            self._items(), self._api(
                _browse_nodes("2189588051", "シール・ステッカー", "文房具・オフィス用品")),
            set(), sleep=0, enable_title_fuzzy=True, enable_genre_gate=False)
        self.assertEqual(m["new_asins"], ["B0LEGO0001"])


class GenreGateResourcesTest(unittest.TestCase):
    """ゲートが成立するには browse_nodes の resource が両経路で要求されていること。"""

    def test_browse_node_resources_requested_on_both_paths(self):
        for resources in (rr.RESOLVE_RESOURCES, rr.FUZZY_MATCH_RESOURCES):
            self.assertIn("browseNodeInfo.browseNodes", resources)
            # .ancestor が無いと root が全件 null → indeterminate 直行でゲートが死ぬ。
            self.assertIn("browseNodeInfo.browseNodes.ancestor", resources)


class GenreGateCliFlagTest(unittest.TestCase):
    def test_no_genre_gate_flag_defaults_true(self):
        src = inspect.getsource(rr.main)
        self.assertIn("--no-genre-gate", src)
        self.assertIn("enable_genre_gate=args.genre_gate", src)


if __name__ == "__main__":
    unittest.main()
