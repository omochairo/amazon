"""Unit tests for build_category_hubs.py (Issue #2687 柱1).

Coverage:
1. _matches      - include hit / exclude veto / no-match.
2. build_hub     - min_ivs floor, ivs_100 desc sort, price tiebreak, top_n cap,
                   text-index gating (no theme text -> excluded).
3. serialize_hub - shape (generated_at/type/count/items) + rank numbering +
                   lowercased url_internal via _record_to_payload_common.
4. run           - end-to-end on a tmp fixture writes hugo/data/features/<theme>.json.
"""
from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock
from datetime import date, timedelta

THIS_DIR = os.path.dirname(os.path.abspath(__file__))
SCRIPTS_DIR = os.path.dirname(THIS_DIR)
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import build_category_hubs as bch  # noqa: E402
from build_feature_lists import ArticleRecord  # noqa: E402


def _rec(asin, ivs_score, ivs_100, best_price, slug=None):
    return ArticleRecord(
        asin=asin,
        slug=slug or asin,
        name=f"name-{asin}",
        image=None,
        ivs_score=ivs_score,
        ivs_100=ivs_100,
        best_price=best_price,
        best_platform="amazon",
        amazon_url=f"https://amazon/{asin}",
    )


class MatchesTest(unittest.TestCase):
    def test_include_hit(self):
        self.assertTrue(bch._matches("これは英語のおもちゃ", bch.THEMES["english"]))

    def test_exclude_veto(self):
        theme = {"include": ["英語"], "exclude": ["建設"]}
        self.assertFalse(bch._matches("英語 英文建設キット", theme))

    def test_no_match(self):
        self.assertFalse(bch._matches("ただの積み木", bch.THEMES["english"]))

    def test_language_notes_do_not_count_as_english(self):
        theme = bch.THEMES["english"]
        for text in (
            "※スピナーは英語表記です。",
            "一部プログラムには英語表記を含む",
            "一部に外国語表記（英語・簡体字）が含まれております",
            "取り扱い説明書2枚（日本語／英語・中国語）",
            "取扱説明書付き (日本語版/英語版)",
            "ガイドブック（英語）",
            "説明書：英語説明書のみ（日本語非対応）",
            "パッケージ・説明書は英語で書かれています",
        ):
            with self.subTest(text=text):
                self.assertFalse(bch._matches(text, theme))

    def test_language_note_does_not_hide_real_english_content(self):
        theme = bch.THEMES["english"]
        self.assertTrue(bch._matches("アルファベットを学べる。説明書は英語", theme))
        self.assertTrue(bch._matches("日本語・英語・中国語の音声を収録", theme))
        self.assertTrue(bch._matches("この説明書は英語学習の手引き", theme))

    def test_abc_listed_with_japanese_letters_does_not_count(self):
        # navi-brain#240: ABC がひらがな・カタカナの練習と並ぶ 1 項目にすぎない商品は
        # 英語のおもちゃとしない (スイスイおえかき れんしゅうボードなど)。
        theme = bch.THEMES["english"]
        for text in (
            "ひらがな、カタカナ、すうじ、abcの練習ができます",
            "ひらがな、すうじ、abcの練習ができます",
            "あいさつ、ひらがな、カタカナ、数字、abcのお勉強ができる",
            "ひらがな46字を学べ、カタカナ、アルファベット、数字にも興味を広げる",
            "遊びながら自然にひらがな・アルファベット・数字を学べる",
        ):
            with self.subTest(text=text):
                self.assertFalse(bch._matches(text, theme))
        # 並びの部分だけを消すので、別に英語の要素があれば残る
        self.assertTrue(bch._matches("ひらがな・abcの練習 えいごの歌も流れる", theme))
        self.assertTrue(bch._matches("英語タブレット。ひらがな、アルファベット", theme))
        self.assertTrue(bch._matches("ひらがなと英語のabcを学べる", theme))
        # 文が切れた後のアルファベットは並びとみなさない
        self.assertTrue(bch._matches("ひらがな表つき。アルファベットの発音を学ぶ", theme))

    def test_all_of_second_path(self):
        # #3654: montessori は明示語が無くても「木製 AND 教具形態」で合格する。
        theme = bch.THEMES["montessori"]
        self.assertTrue(bch._matches("木製 の 型はめ パズル", theme))
        # 形態だけ / 素材だけでは all_of 不成立。
        self.assertFalse(bch._matches("プラスチックの型はめ", theme))
        self.assertFalse(bch._matches("木製の楽器", theme))

    def test_include_beats_missing_all_of(self):
        # 明示語 (include) 単独で合格 = all_of を満たさなくてもよい。
        self.assertTrue(bch._matches("モンテッソーリ の 教材", bch.THEMES["montessori"]))

    def test_montessori_deny_veto(self):
        # 木製 AND 教具形態でも DENY 語 (量産プラ/電子) があれば fail-closed。
        theme = bch.THEMES["montessori"]
        self.assertFalse(bch._matches("木製 型はめ レゴ 互換", theme))
        self.assertFalse(bch._matches("木製 型はめ 電子 メロディ", theme))

    def test_shape_include_and_deny(self):
        # #2687/#2690: 図形・空間 hub。図形語で合格、キャラ/乗り物 DENY で veto。
        theme = bch.THEMES["shape"]
        self.assertTrue(bch._matches("マグ・フォーマー 空間認識 図形", theme))
        self.assertTrue(bch._matches("タングラム 立体パズル", theme))
        # 妖怪ウォッチ立体パズル等のキャラ立体は編集品質のため除外。
        self.assertFalse(bch._matches("妖怪ウォッチ 立体パズル", theme))
        self.assertFalse(bch._matches("レゴ 図形 セット", theme))
        # shape は min_ivs override を持たない (供給潤沢で既定 3.8 で足りる)。
        self.assertNotIn("min_ivs", bch.THEMES["shape"])

    def test_music_include_and_deny(self):
        # brain#67: 楽器・リズム hub。キャラ楽器はこの棚の需要の中心なので残す。
        theme = bch.THEMES["music"]
        self.assertTrue(bch._matches("アンパンマン うちの子天才 シロホン 楽器", theme))
        self.assertTrue(bch._matches("ハペ ベビードラム", theme))
        self.assertTrue(bch._matches("リズム遊び マラカス", theme))
        # 「ドラム」がナーフのドラムマガジンに、「ピアノ」が大人向けレゴに当たる。
        self.assertFalse(bch._matches("ナーフ エリート ドラムマガジン", theme))
        self.assertFalse(bch._matches("レゴ アイデア グランドピアノ", theme))
        # 英語うたマイク等は英語 hub の担当。
        self.assertFalse(bch._matches("くもんの英語うたマイク リズム", theme))
        # 「音楽が鳴る」は電子玩具の説明文に広く出るため include に入れない。
        self.assertFalse(bch._matches("音楽が鳴る 車のおもちゃ", theme))

    def test_hiragana_include_and_deny(self):
        # navi-brain#211 L2: ひらがな・文字 hub。
        theme = bch.THEMES["hiragana"]
        self.assertTrue(bch._matches("くもんのひらがなつみき", theme))
        self.assertTrue(bch._matches("アンパンマン タッチであいうえお", theme))
        self.assertTrue(bch._matches("磁石 50音 ボード", theme))
        # 付属品・遊べる条件の説明にだけ出るもの
        self.assertFalse(bch._matches("くもんの日本地図パズル ひらがなシール", theme))
        self.assertFalse(bch._matches("推理カードゲーム ひらがなが読めなくても楽しめる", theme))
        self.assertFalse(bch._matches("6歳のワーク もじ ひらがな", theme))
        self.assertTrue(bch._matches("磁石 ５０音 ボード", theme))
        # 「文字」は広すぎて入れない
        self.assertFalse(bch._matches("頭文字d ラジコン", theme))


class CraftScienceThemeTest(unittest.TestCase):
    def test_craft_science_include_and_deny(self):
        # navi-brain#218 craft-science-kits: 工作・実験キット hub。
        theme = bch.THEMES["craft-science"]
        self.assertTrue(bch._matches("学研の科学 水素エネルギーロケット", theme))
        self.assertTrue(bch._matches("はじめてのダンボール工作キット きょうりゅう", theme))
        self.assertTrue(bch._matches("4m キッチンサイエンスセット 自由研究", theme))
        self.assertTrue(bch._matches("アーテック 手回し発電組立キット", theme))
        # トミカの「化石運搬車」・プラモデルの「組み立てキット」・体験の題材に化石発掘を挙げる電子玩具
        self.assertFalse(bch._matches("トミカ no.57 化石運搬車 化石発掘", theme))
        self.assertFalse(bch._matches("ミニプラ ギャバリオン 組み立てキット", theme))
        self.assertFalse(bch._matches("sega fave epico たいけん100 化石発掘", theme))
        # タグを特集へ振り替えた語は当てる (category_hub_tags.yaml と揃える)
        self.assertTrue(bch._matches("ペットボトル 科学工作", theme))
        self.assertTrue(bch._matches("実験・科学 セット", theme))
        self.assertFalse(bch._matches("竹ひご 工作キット 材料", theme))
        # 「工作」「科学」単独は広すぎて入れない
        self.assertFalse(bch._matches("知育 科学 工作 おもちゃ", theme))


class RideOnThemeTest(unittest.TestCase):
    def test_ride_on_include_and_deny(self):
        theme = bch.THEMES["ride-on"]
        self.assertTrue(bch._matches("アンパンマン ゴー!ゴー!バギー 乗用玩具", theme))
        self.assertTrue(bch._matches("ラングスジャパン バランスバイク ミニ", theme))
        self.assertTrue(bch._matches("エデュテ ベビーファーストウォーカー 手押し車", theme))
        self.assertFalse(bch._matches("brio プッシュ＆ゴー キリン 手押し車", theme))
        # タグを特集へ振り替えた語は当てる (category_hub_tags.yaml と揃える)
        self.assertTrue(bch._matches("ストライダー キックバイク", theme))
        # 「乗り物」だけの車のおもちゃ・レゴの乗り物・付属品・説明文で触れるだけの物は入れない
        self.assertFalse(bch._matches("トミカ 乗り物 ミニカー セット", theme))
        self.assertFalse(bch._matches("レゴ シティ 乗用 ポリスカー", theme))
        self.assertFalse(bch._matches("バランスバイク専用スタンド", theme))
        self.assertFalse(bch._matches("モンテッソーリ 指先レッスンボックス 手押し車 色認識", theme))


class KotobaThemeTest(unittest.TestCase):
    def test_kotoba_include_and_deny(self):
        theme = bch.THEMES["kotoba"]
        self.assertTrue(bch._matches("アンパンマン ことばずかん3000 英語も", theme))
        self.assertTrue(bch._matches("アンパンマンおしゃべりパソコン", theme))
        self.assertTrue(bch._matches("最強王図鑑パソコン", theme))
        self.assertTrue(bch._matches("もじぴったん 言葉遊び", theme))
        self.assertTrue(bch._matches("おしゃべりパウフェクトずかん", theme))
        # 説明文の「言葉の発達」「語彙力」だけでは当てない (おままごと・ブロックが混ざる)
        self.assertFalse(bch._matches("木製おままごと 親子の会話から言葉の発達を学べる", theme))
        self.assertFalse(bch._matches("デュプロ 語彙力や表現力を伸ばせます", theme))
        # 「パソコン」単独 (AC アダプターの説明) は当てない
        self.assertFalse(bch._matches("バンダイ用 acアダプター 知育 パソコン 対応", theme))
        # 「かかるため」に当たる「かるた」、話すだけの電子玩具、会話ゲームは入れない
        self.assertFalse(bch._matches("押す力が前方にかかるため前輪が浮かない", theme))
        self.assertFalse(bch._matches("アンパンマンがおしゃべり! わくわくドームキャッチャー", theme))
        self.assertFalse(bch._matches("会話型心理ゲーム 人狼", theme))
        # 英語が主の物・付属品・説明文の言い回し
        self.assertFalse(bch._matches("おしゃべりバイリンガル・スマートフォン ことば", theme))
        self.assertFalse(bch._matches("leapfrog abcフォニックス ワードビルダー ことば", theme))
        self.assertFalse(bch._matches("アンパンマン 知育パッド アダプタ", theme))
        self.assertFalse(bch._matches("カードのお題を言葉を使わずに表現", theme))
        # タグを特集へ振り替えた語は当てる (category_hub_tags.yaml と揃える)
        self.assertTrue(bch._matches("言葉遊び カードゲーム", theme))


class ThemeMinIvsOverrideTest(unittest.TestCase):
    def test_montessori_override_present(self):
        # #3654: montessori だけ 3.4 に緩和され、他テーマは既定を継承する。
        self.assertEqual(bch.THEMES["montessori"]["min_ivs"], 3.4)
        self.assertNotIn("min_ivs", bch.THEMES["english"])

    def test_run_uses_theme_min_ivs(self):
        # ivs=3.5 の木製教具は既定 3.8 では落ち、montessori override 3.4 で拾われる。
        records = [_rec("W1", 3.5, 70, 1200)]
        text = {"W1": "木製 の 紐通し おもちゃ"}
        theme = bch.THEMES["montessori"]
        got = bch.build_hub(records, text, theme,
                            top_n=10, min_ivs=theme.get("min_ivs", 3.8))
        self.assertEqual([r.asin for r in got], ["W1"])
        # 既定 3.8 なら同じ record は落ちる (override が効いている証明)。
        dropped = bch.build_hub(records, text, theme, top_n=10, min_ivs=3.8)
        self.assertEqual(dropped, [])


class BuildHubTest(unittest.TestCase):
    def setUp(self):
        self.theme = {"include": ["英語"], "exclude": []}
        self.records = [
            _rec("A", 4.5, 90, 2000),
            _rec("B", 4.8, 95, 3000),
            _rec("C", 3.0, 60, 1000),   # below min_ivs
            _rec("D", 4.0, 95, 1500),   # ties B on ivs_100, cheaper
            _rec("E", 4.2, 80, 500),    # has theme text but we omit -> excluded
        ]
        self.text = {
            "A": "英語 abc", "B": "英語 フォニックス",
            "C": "英語 かるた", "D": "英語 タブレット",
            # E intentionally absent from index
        }

    def test_min_ivs_and_text_gate(self):
        out = bch.build_hub(self.records, self.text, self.theme,
                            top_n=10, min_ivs=3.8)
        asins = [r.asin for r in out]
        self.assertNotIn("C", asins)  # below min_ivs
        self.assertNotIn("E", asins)  # no theme text

    def test_sort_and_price_tiebreak(self):
        out = bch.build_hub(self.records, self.text, self.theme,
                            top_n=10, min_ivs=3.8)
        # ivs_100 desc; B(95,3000) vs D(95,1500) tie -> cheaper D first
        self.assertEqual([r.asin for r in out], ["D", "B", "A"])

    def test_top_n_cap(self):
        out = bch.build_hub(self.records, self.text, self.theme,
                            top_n=1, min_ivs=3.8)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0].asin, "D")


class SerializeTest(unittest.TestCase):
    def test_shape_and_rank(self):
        items = [_rec("AbC", 4.5, 90, 2000, slug="Slug-One")]
        payload = bch.serialize_hub(items, "english", "2026-06-23T00:00:00Z")
        self.assertEqual(payload["type"], "english")
        self.assertEqual(payload["count"], 1)
        it = payload["items"][0]
        self.assertEqual(it["rank"], 1)
        # #3364: url_internal は /products/{asin}/ 形式 (slug ではなく asin)。
        self.assertEqual(it["url_internal"], "/products/abc/")  # lowercased


class RunTest(unittest.TestCase):
    def test_end_to_end_writes_theme_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            adir = pathlib.Path(tmp) / "articles"
            adir.mkdir()
            doc = {
                "slug": "eigo-toy",
                "title": "英語のおもちゃ",
                "tags": ["英語"],
                "keywords": ["フォニックス"],
                "product": {
                    "asin": "B0ENG1",
                    "name": "英語トイ",
                    "brand": "ACME",
                    "ivs_score": 4.5,
                    "best_price": 2000,
                    "best_platform": "amazon",
                    "prices": {"amazon": {"url": "https://amazon/B0ENG1"}},
                },
            }
            (adir / "2026-06-01-B0ENG1.json").write_text(
                json.dumps(doc, ensure_ascii=False), encoding="utf-8")
            out = pathlib.Path(tmp) / "features"
            # min_ivs=0: load_articles recomputes the score via score_calculator,
            # and the minimal fixture scores low; this test exercises pipeline
            # wiring (load -> classify -> serialize -> write), not the floor.
            counts = bch.run(adir, out, top_n=24, min_ivs=0.0,
                             themes=["english"])
            self.assertEqual(counts["english"], 1)
            data = json.loads((out / "english.json").read_text(encoding="utf-8"))
            self.assertEqual(data["items"][0]["asin"], "B0ENG1")

    def test_theme_lists_same_product_once(self):
        """同じ商品の別出品 (ASIN 違い・同じ名前) はテーマ特集の上位に 1 回だけ。"""
        with tempfile.TemporaryDirectory() as tmp:
            adir = pathlib.Path(tmp) / "articles"
            adir.mkdir()
            for asin, name in [("B0ENG1", "アンパンマン ことばずかんPremium"),
                               ("B0ENG2", "アンパンマン ことばずかん Premium"),
                               ("B0ENG3", "べつの英語トイ")]:
                doc = {
                    "slug": f"eigo-{asin}", "title": "英語のおもちゃ",
                    "tags": ["英語"], "keywords": ["フォニックス"],
                    "product": {
                        "asin": asin, "name": name, "brand": "ACME",
                        "ivs_score": 4.5, "best_price": 2000, "best_platform": "amazon",
                        "prices": {"amazon": {"url": f"https://amazon/{asin}"}},
                    },
                }
                (adir / f"2026-06-01-{asin}.json").write_text(
                    json.dumps(doc, ensure_ascii=False), encoding="utf-8")
            out = pathlib.Path(tmp) / "features"
            # top_n=2: 除いた別出品の枠に次の商品が繰り上がる
            counts = bch.run(adir, out, top_n=2, min_ivs=0.0, themes=["english"])
            self.assertEqual(counts["english"], 2)
            data = json.loads((out / "english.json").read_text(encoding="utf-8"))
            names = [it["name"] for it in data["items"]]
            self.assertEqual(sum("ことばずかん" in n for n in names), 1)
            self.assertIn("べつの英語トイ", names)


class DedupeSameProductTest(unittest.TestCase):
    def _named(self, asin, ivs100, name):
        r = _rec(asin, 4.5, ivs100, 3000)
        r.name = name
        return r

    def test_keeps_first_listing_and_order(self):
        pool = [self._named("A", 95, "たまごっちオリジナル Lots of Love"),
                self._named("B", 90, "べつの商品"),
                self._named("C", 85, "たまごっちオリジナル Lots of Love"),
                self._named("D", 80, "もうひとつの商品")]
        self.assertEqual([r.asin for r in bch.dedupe_same_product(pool)], ["A", "B", "D"])

    def test_name_contained_in_other_is_same(self):
        # 6 文字以上の名前がもう一方に含まれていれば同じ商品 (_same_product の判定のまま)
        pool = [self._named("A", 95, "ピタゴラス BASIC ボールコースター"),
                self._named("B", 90, "ピタゴラス BASIC ボールコースターサウンド")]
        self.assertEqual([r.asin for r in bch.dedupe_same_product(pool)], ["A"])

    def test_listed_asin_group_is_same(self):
        # 名前の判定では拾えない色違いは SAME_PRODUCT_ASINS の組で 1 件にする (navi-brain#240)
        pool = [self._named("B0D2CKNQWY", 95, "あんよでキック！感覚が育つ4WAYバイリンガル・ピアノジム"),
                self._named("B", 90, "べつの商品"),
                self._named("B0GBTC7MJV", 85, "あんよでキック ピアノジム")]
        self.assertEqual([r.asin for r in bch.dedupe_same_product(pool)], ["B0D2CKNQWY", "B"])
        self.assertEqual([r.asin for r in bch.dedupe_same_product(pool[::-1])], ["B0GBTC7MJV", "B"])

    def test_theme_brand_cap_applies_to_list_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            adir = pathlib.Path(tmp) / "articles"
            adir.mkdir()
            brands = ["ACME"] * 8 + ["BETA"] * 2
            for i, brand in enumerate(brands):
                asin = f"B0CAP{i}"
                doc = {
                    "slug": f"eigo-{asin}", "title": "英語のおもちゃ", "tags": ["英語"],
                    "product": {
                        "asin": asin, "name": f"商品その{i}番の英語トイ", "brand": brand,
                        "ivs_score": 4.9 - i * 0.05, "best_price": 2000,
                        "best_platform": "amazon",
                        "prices": {"amazon": {"url": f"https://amazon/{asin}"}},
                    },
                }
                (adir / f"2026-06-01-{asin}.json").write_text(
                    json.dumps(doc, ensure_ascii=False), encoding="utf-8")
            out = pathlib.Path(tmp) / "features"
            bch.run(adir, out, top_n=8, min_ivs=0.0, themes=["english", "programming"])
            data = json.loads((out / "english.json").read_text(encoding="utf-8"))
            listed = [it["asin"] for it in data["items"]]
            self.assertEqual(len(listed), 8)
            self.assertEqual(sum(brands[int(a[-1])] == "ACME" for a in listed), 6)
            self.assertEqual(data["max_per_brand"], 6)
            other = json.loads((out / "programming.json").read_text(encoding="utf-8"))
            self.assertNotIn("max_per_brand", other)

    def test_short_names_are_not_merged(self):
        pool = [self._named("A", 95, "abc"), self._named("B", 90, "abc")]
        self.assertEqual([r.asin for r in bch.dedupe_same_product(pool)], ["A", "B"])


class ParseMinMonthsTest(unittest.TestCase):
    def test_years_variants(self):
        self.assertEqual(bch.parse_min_months("3歳以上"), 36)
        self.assertEqual(bch.parse_min_months("3歳〜"), 36)
        self.assertEqual(bch.parse_min_months("3歳〜6歳"), 36)  # 最小を採る
        self.assertEqual(bch.parse_min_months("3才"), 36)       # 才→歳

    def test_half_year_variants(self):
        self.assertEqual(bch.parse_min_months("1歳6ヶ月〜"), 18)
        self.assertEqual(bch.parse_min_months("1.5歳〜"), 18)
        self.assertEqual(bch.parse_min_months("1歳半〜"), 18)

    def test_months_only(self):
        self.assertEqual(bch.parse_min_months("0ヶ月〜"), 0)
        self.assertEqual(bch.parse_min_months("6ヶ月〜"), 6)
        self.assertEqual(bch.parse_min_months("18ヶ月〜"), 18)

    def test_none_cases(self):
        self.assertIsNone(bch.parse_min_months(None))
        self.assertIsNone(bch.parse_min_months(""))
        self.assertIsNone(bch.parse_min_months("対象年齢の記載なし"))


class BuildAgeHubTest(unittest.TestCase):
    def setUp(self):
        # 1歳 hub = [12, 24)
        self.hub = bch.AGE_HUBS["age-1"]
        self.records = [
            _rec("A", 4.5, 90, 2000),
            _rec("B", 4.8, 95, 3000),
            _rec("C", 3.0, 60, 1000),   # below min_ivs
            _rec("D", 4.0, 95, 1500),   # ties B, cheaper
            _rec("E", 4.2, 80, 500),    # min_months out of range
            _rec("F", 4.2, 80, 700),    # no age data
        ]
        self.mm = {"A": 12, "B": 18, "C": 12, "D": 23, "E": 36, "F": None}

    def test_range_and_floor_gate(self):
        out = bch.build_age_hub(self.records, self.mm, self.hub,
                                top_n=10, min_ivs=3.8)
        asins = [r.asin for r in out]
        self.assertNotIn("C", asins)  # below min_ivs
        self.assertNotIn("E", asins)  # 36mo -> not in [12,24)
        self.assertNotIn("F", asins)  # None age

    def test_sort_price_tiebreak(self):
        out = bch.build_age_hub(self.records, self.mm, self.hub,
                                top_n=10, min_ivs=3.8)
        self.assertEqual([r.asin for r in out], ["D", "B", "A"])


class AgeHubBrandCapTest(unittest.TestCase):
    """年齢 hub の同一メーカー上限 (navi-brain#95)。"""

    def setUp(self):
        self.hub = bch.AGE_HUBS["age-1"]
        # スコア順: X1 X2 X3 (メーカー X) > Y1 > Z1 > N1 (brand 不明)
        self.records = [
            _rec("X1", 4.9, 99, 1000),
            _rec("X2", 4.9, 98, 1000),
            _rec("X3", 4.9, 97, 1000),
            _rec("Y1", 4.5, 90, 1000),
            _rec("Z1", 4.4, 88, 1000),
            _rec("N1", 4.3, 86, 1000),
        ]
        self.mm = {r.asin: 12 for r in self.records}
        self.brands = {"X1": "X", "X2": "X", "X3": "X", "Y1": "Y", "Z1": "Z"}

    def _asins(self, **kw):
        return [r.asin for r in bch.build_age_hub(
            self.records, self.mm, self.hub, min_ivs=3.8, **kw)]

    def test_no_cap_by_default(self):
        self.assertEqual(self._asins(top_n=3), ["X1", "X2", "X3"])

    def test_cap_spreads_brands_in_score_order(self):
        out = self._asins(top_n=3, brand_index=self.brands, max_per_brand=1)
        self.assertEqual(out, ["X1", "Y1", "Z1"])

    def test_unknown_brand_is_never_capped(self):
        out = self._asins(top_n=4, brand_index=self.brands, max_per_brand=1)
        self.assertEqual(out, ["X1", "Y1", "Z1", "N1"])

    def test_backfills_when_brands_run_out(self):
        # 上限で外した X2 を戻して top_n を満たし、並びはスコア順に戻す
        out = self._asins(top_n=5, brand_index=self.brands, max_per_brand=1)
        self.assertEqual(out, ["X1", "X2", "Y1", "Z1", "N1"])

    def test_zero_disables_cap(self):
        out = self._asins(top_n=3, brand_index=self.brands, max_per_brand=0)
        self.assertEqual(out, ["X1", "X2", "X3"])


class AgeHubSameProductTest(unittest.TestCase):
    """年齢 hub に同じ商品の別出品を並べない (navi-brain#240)。"""

    def setUp(self):
        self.hub = bch.AGE_HUBS["age-4"]
        self.records = [
            _rec("P1", 4.9, 99, 2600),
            _rec("P2", 4.9, 98, 3300),  # P1 と同名の別出品
            _rec("Q1", 4.5, 90, 1000),
            _rec("R1", 4.4, 88, 1000),
        ]
        self.records[0].name = "くもんの日本地図パズル"
        self.records[1].name = "くもんの日本地図パズル"
        self.mm = {r.asin: 60 for r in self.records}

    def _asins(self, **kw):
        return [r.asin for r in bch.build_age_hub(
            self.records, self.mm, self.hub, min_ivs=3.8, **kw)]

    def test_drops_duplicate_and_backfills(self):
        self.assertEqual(self._asins(top_n=3), ["P1", "Q1", "R1"])

    def test_duplicate_does_not_come_back_through_brand_cap_backfill(self):
        brands = {r.asin: "X" for r in self.records}
        out = self._asins(top_n=4, brand_index=brands, max_per_brand=1)
        self.assertEqual(out, ["P1", "Q1", "R1"])


class BuildBrandIndexTest(unittest.TestCase):
    def _write(self, adir, asin, brand):
        doc = {"slug": asin, "product": {"asin": asin, "brand": brand}}
        (adir / f"2026-06-01-{asin}.json").write_text(
            json.dumps(doc, ensure_ascii=False), encoding="utf-8")

    def test_variants_share_a_key_and_unknowns_stay_apart(self):
        with tempfile.TemporaryDirectory() as tmp:
            adir = pathlib.Path(tmp)
            self._write(adir, "B0LEGO0001", "レゴ(LEGO)")
            self._write(adir, "B0LEGO0002", "LEGO")
            self._write(adir, "B0UNKN0001", "Zzqx Toys")
            self._write(adir, "B0UNKN0002", "Qqwv Works")
            self._write(adir, "B0EMPTY001", "")
            idx = bch.build_brand_index(adir)
        self.assertEqual(idx["B0LEGO0001"], idx["B0LEGO0002"])
        # taxonomy に無いメーカー同士を「ノーブランド」1 枠にまとめない
        self.assertNotEqual(idx["B0UNKN0001"], idx["B0UNKN0002"])
        self.assertNotIn("B0EMPTY001", idx)


class RunAgeHubBrandCapTest(unittest.TestCase):
    def test_capped_items_move_to_lineup(self):
        with tempfile.TemporaryDirectory() as tmp:
            adir = pathlib.Path(tmp) / "articles"
            adir.mkdir()
            for i, score in enumerate([4.9, 4.8, 4.7]):
                asin = f"B0LEGOCAP{i}"
                doc = {
                    "slug": asin, "title": "t",
                    "persona_fit": {"age_range": "1歳〜"},
                    "product": {"asin": asin, "name": asin, "brand": "レゴ",
                                "ivs_score": score, "best_price": 1000,
                                "best_platform": "amazon",
                                "prices": {"amazon": {"url": "https://amazon/x"}}},
                }
                (adir / f"2026-06-01-{asin}.json").write_text(
                    json.dumps(doc, ensure_ascii=False), encoding="utf-8")
            out = pathlib.Path(tmp) / "features"
            bch.run(adir, out, top_n=2, min_ivs=0.0, themes=[],
                    age_hubs=["age-1"], age_max_per_brand=1)
            data = json.loads((out / "age-1.json").read_text(encoding="utf-8"))
        # メーカーが 1 社しか無い bucket は、件数を減らさず埋め戻す
        self.assertEqual([i["asin"] for i in data["items"]],
                         ["B0LEGOCAP0", "B0LEGOCAP1"])
        self.assertEqual([i["asin"] for i in data["lineup"]], ["B0LEGOCAP2"])


class RunAgeHubTest(unittest.TestCase):
    def test_end_to_end_writes_age_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            adir = pathlib.Path(tmp) / "articles"
            adir.mkdir()
            doc = {
                "slug": "ichi-toy",
                "title": "1歳のおもちゃ",
                "persona_fit": {"age_range": "1歳〜"},
                "product": {
                    "asin": "B0AGE1",
                    "name": "つみき",
                    "ivs_score": 4.5,
                    "best_price": 2000,
                    "best_platform": "amazon",
                    "prices": {"amazon": {"url": "https://amazon/B0AGE1"}},
                },
            }
            (adir / "2026-06-01-B0AGE1.json").write_text(
                json.dumps(doc, ensure_ascii=False), encoding="utf-8")
            out = pathlib.Path(tmp) / "features"
            counts = bch.run(adir, out, top_n=24, min_ivs=0.0,
                             themes=[], age_hubs=["age-1"])
            self.assertEqual(counts["age-1"], 1)
            data = json.loads((out / "age-1.json").read_text(encoding="utf-8"))
            self.assertEqual(data["type"], "age-1")
            self.assertEqual(data["items"][0]["asin"], "B0AGE1")


class BuildAgeLineupTest(unittest.TestCase):
    """Slice A: 年齢hub 全ラインナップ節 (min_ivs ゲート無し・top-24 除外)。"""

    def setUp(self):
        # 1歳 hub = [12, 24)
        self.hub = bch.AGE_HUBS["age-1"]
        self.records = [
            _rec("A", 4.5, 90, 2000),
            _rec("B", 4.8, 95, 3000),
            _rec("C", 1.0, 20, 1000),   # low ivs_score but still bucket member
            _rec("D", 4.0, 95, 1500),   # ties B, cheaper
            _rec("E", 4.2, 80, 500),    # out of age range
            _rec("F", 4.2, 80, 700),    # no age data
        ]
        self.mm = {"A": 12, "B": 18, "C": 12, "D": 23, "E": 36, "F": None}

    def test_no_min_ivs_gate_low_score_included(self):
        out = bch.build_age_lineup(self.records, self.mm, self.hub, exclude_asins=set())
        asins = [r.asin for r in out]
        self.assertIn("C", asins)  # low ivs_score is NOT dropped (crawl discovery)
        self.assertNotIn("E", asins)  # still gated by age range
        self.assertNotIn("F", asins)  # still gated by missing age data

    def test_excludes_top24_asins(self):
        out = bch.build_age_lineup(self.records, self.mm, self.hub,
                                   exclude_asins={"D", "B"})
        asins = [r.asin for r in out]
        self.assertNotIn("D", asins)
        self.assertNotIn("B", asins)
        self.assertIn("A", asins)
        self.assertIn("C", asins)

    def test_sort_ivs_desc_price_asc_tiebreak(self):
        out = bch.build_age_lineup(self.records, self.mm, self.hub, exclude_asins=set())
        self.assertEqual([r.asin for r in out], ["D", "B", "A", "C"])


class LineupEntryTest(unittest.TestCase):
    def test_minimal_fields_and_lowercased_url(self):
        rec = _rec("AbC1", 4.5, 90, 2000)
        entry = bch._lineup_entry(rec, 18)
        self.assertEqual(entry, {
            "asin": "AbC1",
            "name": "name-AbC1",
            "url_internal": "/products/abc1/",
            "ivs_100": 90,
            "age_min_months": 18,
        })


class SerializeHubLineupTest(unittest.TestCase):
    def test_lineup_key_present_when_given(self):
        items = [_rec("A", 4.5, 90, 2000)]
        lineup = [bch._lineup_entry(_rec("B", 3.0, 40, 500), 12)]
        payload = bch.serialize_hub(items, "age-1", "2026-07-20T00:00:00Z",
                                    lineup=lineup)
        self.assertEqual(payload["lineup"], lineup)

    def test_lineup_key_absent_when_omitted(self):
        items = [_rec("A", 4.5, 90, 2000)]
        payload = bch.serialize_hub(items, "english", "2026-07-20T00:00:00Z")
        self.assertNotIn("lineup", payload)


class RunAgeHubLineupTest(unittest.TestCase):
    def test_lineup_holds_top_n_overflow(self):
        with tempfile.TemporaryDirectory() as tmp:
            adir = pathlib.Path(tmp) / "articles"
            adir.mkdir()

            def _doc(asin, price):
                return {
                    "slug": f"toy-{asin}",
                    "title": "1歳のおもちゃ",
                    "persona_fit": {"age_range": "1歳〜"},
                    "product": {
                        "asin": asin,
                        "name": f"name-{asin}",
                        "ivs_score": 4.5,
                        "best_price": price,
                        "best_platform": "amazon",
                        "prices": {"amazon": {"url": f"https://amazon/{asin}"}},
                    },
                }

            # 2 商品を投入し top_n=1 で強制的に 1 件だけ curated 入りさせる。
            # price だけ差をつけて build_age_hub の同点タイブレーク (安価優先) で
            # B0TOP1 (安い) が items に残り、B0TAIL1 が lineup に落ちる想定。
            for asin, price in [("B0TOP1", 1000), ("B0TAIL1", 5000)]:
                (adir / f"2026-06-01-{asin}.json").write_text(
                    json.dumps(_doc(asin, price), ensure_ascii=False),
                    encoding="utf-8")

            out = pathlib.Path(tmp) / "features"
            bch.run(adir, out, top_n=1, min_ivs=0.0, themes=[], age_hubs=["age-1"])
            data = json.loads((out / "age-1.json").read_text(encoding="utf-8"))
            self.assertEqual([it["asin"] for it in data["items"]], ["B0TOP1"])
            lineup_asins = [e["asin"] for e in data["lineup"]]
            self.assertEqual(lineup_asins, ["B0TAIL1"])
            for entry in data["lineup"]:
                self.assertEqual(
                    set(entry.keys()),
                    {"asin", "name", "url_internal", "ivs_100", "age_min_months"})


class HubIndexTest(unittest.TestCase):
    def test_write_hub_index_shape(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = pathlib.Path(tmp)
            entries = [{"key": "english", "label": "英語", "url": "/english-toys/"}]
            bch._write_hub_index(out, entries)
            data = json.loads((out / "hub_index.json").read_text(encoding="utf-8"))
            self.assertEqual(data, entries)

    def test_run_writes_hub_index_for_themes_and_age_hubs(self):
        with tempfile.TemporaryDirectory() as tmp:
            adir = pathlib.Path(tmp) / "articles"
            adir.mkdir()
            doc = {
                "slug": "eigo-toy",
                "title": "英語のおもちゃ",
                "tags": ["英語"],
                "persona_fit": {"age_range": "1歳〜"},
                "product": {
                    "asin": "B0ENG1",
                    "name": "英語トイ",
                    "brand": "ACME",
                    "ivs_score": 4.5,
                    "best_price": 2000,
                    "best_platform": "amazon",
                    "prices": {"amazon": {"url": "https://amazon/B0ENG1"}},
                },
            }
            (adir / "2026-06-01-B0ENG1.json").write_text(
                json.dumps(doc, ensure_ascii=False), encoding="utf-8")
            out = pathlib.Path(tmp) / "features"
            bch.run(adir, out, top_n=24, min_ivs=0.0,
                   themes=["english"], age_hubs=["age-1"])
            hub_index = json.loads((out / "hub_index.json").read_text(encoding="utf-8"))
            self.assertEqual(hub_index, [
                {"key": "english", "label": "英語", "url": "/english-toys/"},
                {"key": "age-1", "label": "1歳", "url": "/toys-age-1/"},
            ])



class RankingHistoryTests(unittest.TestCase):
    def test_window_and_year_boundary_deduplicate_days(self):
        # history は挿入順 (= 古い順)。12-01 は窓 (30 日) の外、01-01 の重複は 1 日として最高順位を取る。
        history = {"A": {"history": [
            {"d": "12-01", "r": 2}, {"d": "12-31", "r": 12},
            {"d": "01-01", "r": 8}, {"d": "01-01", "r": 5},
        ]}}
        self.assertEqual(bch.rank_metrics(history, "A", date(2026, 1, 2)), (2, 5))

    def test_priority_and_serialization(self):
        low_score = _rec("A", 3.8, 75, 1000)
        high_score = _rec("B", 4.5, 90, 1000)
        ordinary = _rec("C", 4.9, 99, 1000)
        history = {"A": {"history": [{"d": f"01-{n:02d}", "r": 20} for n in (1, 2, 3)]}}
        items = bch.prioritize_ranked([high_score, ordinary, low_score], history, date(2026, 1, 3))
        self.assertEqual([x.asin for x in items], ["A", "B", "C"])
        payload = bch.serialize_hub(items, "math", "now")
        self.assertEqual(payload["items"][0]["rank_days_30"], 3)
        self.assertEqual(payload["items"][0]["best_rank_30"], 20)


class NewArrivalsTests(unittest.TestCase):
    def test_first_last_seen_and_year_boundary(self):
        history = {"A": {"history": [{"d": "12-28", "r": 8}, {"d": "01-02", "r": 5}, {"d": "01-05", "r": 3}]}}
        self.assertEqual(bch.first_last_seen(history, "A", date(2027, 1, 5)),
                         (date(2026, 12, 28), date(2027, 1, 5)))

    def test_release_date_patterns(self):
        for title in ("【2026年11月21日発売 予約商品】Tamagotchi", "Tamagotchi ｜【予約 2026/11/21】発売日前日出荷｜"):
            self.assertEqual(bch.parse_release_date(title), date(2026, 11, 21))
        for title in ("【ご予約 11月中旬発送予定】", "[2026年11月21日出荷予定] タカラトミー", "2026年2月30日発売",
                      # 予約が付いていても、出荷日・発送日・予約の受付開始日は発売日ではない
                      "【予約】2026年11月21日出荷予定", "【予約商品】2026/11/21発送予定", "予約開始 2026/11/01",
                      "【予約受付中】2026/11/30まで",
                      # 型番などの長い数字の一部には当てない
                      "【予約】型番2026-11-210", "JAN 12026-11-21発売"):
            self.assertIsNone(bch.parse_release_date(title), title)
        # 「発売」が出荷より先なら発売日として採る
        self.assertEqual(bch.parse_release_date("【予約 2026/11/21】発売日前日出荷"), date(2026, 11, 21))

    def test_window_boundaries(self):
        # 初登場は今日を含む 30 日 (29 日前まで)、最終観測は今日を含む 7 日 (6 日前まで)
        today = date(2026, 11, 14)
        cases = {"F29": (29, 1), "F30": (30, 1), "L6": (10, 6), "L7": (10, 7)}
        records, history, ages = [], {}, {}
        for asin, (first_days, last_days) in cases.items():
            records.append(_rec(asin, 4.5, 80, 1000))
            history[asin] = {"history": [
                {"d": (today - timedelta(days=first_days)).strftime("%m-%d"), "r": 5},
                {"d": (today - timedelta(days=last_days)).strftime("%m-%d"), "r": 5},
            ]}
            ages[asin] = 36
        chosen = {r.asin for r in bch.select_new_arrivals(records, history, ages, {}, today=today)}
        self.assertEqual(chosen, {"F29", "L6"})

    def test_release_info_in_payload(self):
        today = date(2026, 11, 14)
        names = {"UP": "【2026年11月21日発売 予約商品】A", "RECENT": "2026年11月1日発売 B",
                 "OLD": "2026年9月1日発売 C", "NONE": "D"}
        records = [_rec(a, 4.5, 80, 1000) for a in names]
        history = {a: {"name": n, "history": [{"d": "11-10", "r": 3}, {"d": "11-13", "r": 3}]}
                   for a, n in names.items()}
        ages = {a: 36 for a in names}
        payload = {p["asin"]: p for p in bch._new_arrivals_payload(
            bch.select_new_arrivals(records, history, ages, {}, today=today))}
        self.assertEqual((payload["UP"]["release_label"], payload["UP"]["release_upcoming"]), ("11/21", True))
        self.assertEqual((payload["RECENT"]["release_label"], payload["RECENT"]["release_upcoming"]), ("11/1", False))
        self.assertNotIn("release_label", payload["OLD"])  # 30 日より前の発売は出さない
        self.assertNotIn("release_label", payload["NONE"])
        self.assertEqual(payload["UP"]["first_seen_label"], "11/10")

    def test_selection_windows_score_age_brand_and_limit(self):
        today = date(2026, 11, 14)
        records, history, ages, brands = [], {}, {}, {}
        for n in range(9):
            asin = f"A{n}"
            records.append(_rec(asin, 4.5, 61 if n != 8 else 60, 1000))
            first = (today - timedelta(days=10 if n < 6 else 40)).strftime("%m-%d")
            last = (today - timedelta(days=10 if n == 6 else 1)).strftime("%m-%d")
            history[asin] = {"history": [{"d": first, "r": 10}, {"d": last, "r": n + 1}]}
            ages[asin] = 36 if n != 7 else 72
            brands[asin] = "same" if n < 4 else f"brand{n}"
        del ages["A5"]
        chosen = bch.select_new_arrivals(records, history, ages, brands, today=today)
        # 上限内は A0, A1 (same) と A4 の 3 件。MIN (4) に足りないので A2 を 1 件だけ戻す
        self.assertEqual([r.asin for r in chosen], ["A0", "A1", "A2", "A4"])
        self.assertNotIn("A6", [r.asin for r in chosen])
        self.assertNotIn("A7", [r.asin for r in chosen])
        self.assertNotIn("A8", [r.asin for r in chosen])
        self.assertEqual(len(bch.select_new_arrivals(records, history, ages, brands, today=today,
                                                     age_range=(0, 36))), 0)

    def test_first_seen_and_last_seen_boundaries_and_maximum(self):
        today = date(2026, 11, 14)
        records, history, ages, brands = [], {}, {}, {}
        for n in range(10):
            asin = f"M{n}"
            records.append(_rec(asin, 4.5, 70, 1000))
            first_days = 10 if n < 8 else 20
            last_days = 10 if n >= 8 else 1
            history[asin] = {"history": [
                {"d": (today - timedelta(days=first_days)).strftime("%m-%d"), "r": n + 1},
                {"d": (today - timedelta(days=last_days)).strftime("%m-%d"), "r": n + 1},
            ]}
            ages[asin] = 36 if n < 8 else 48
            brands[asin] = f"brand{n}"
        # M8 は初登場が範囲内でも最終掲載が10日前なので除外。M9 は同様に除外。
        result = bch.select_new_arrivals(records, history, ages, brands, today=today)
        self.assertEqual(len(result), bch.NEW_ARRIVAL_MAX)
        self.assertEqual([r.asin for r in result], [f"M{n}" for n in range(6)])
        # 20日前に初登場した商品は期間内、40日前なら期間外。
        history["M8"]["history"][-1]["d"] = (today - timedelta(days=1)).strftime("%m-%d")
        history["M9"]["history"][0]["d"] = (today - timedelta(days=40)).strftime("%m-%d")
        self.assertNotIn("M8", [r.asin for r in bch.select_new_arrivals(records, history, ages, brands, today=today)])

    def test_brand_cap_backfills_only_up_to_minimum(self):
        # 同じメーカーばかりで上限 2 件だと MIN (4) に届かない → 外した品を MIN まで戻す
        today = date(2026, 11, 14)
        records = [_rec(f"B{i}", 4.5, 80, 1000) for i in range(6)]
        history = {f"B{i}": {"history": [{"d": f"11-{10 - i:02d}", "r": i + 1}, {"d": "11-13", "r": i + 1}]}
                   for i in range(6)}
        ages = {f"B{i}": 36 for i in range(6)}
        brands = {f"B{i}": "bandai" for i in range(5)}
        brands["B5"] = "other"
        chosen = bch.select_new_arrivals(records, history, ages, brands, today=today)
        # 上限内: B0, B1 (bandai) と B5 (other) の 3 件 → B2 を 1 件だけ戻し、初登場の新しい順に並べる
        self.assertEqual([r.asin for r in chosen], ["B0", "B1", "B2", "B5"])

    def test_minimum_age_range(self):
        today = date(2026, 11, 14)
        records = [_rec(str(i), 4.5, 80, 1000) for i in range(4)]
        history = {str(i): {"history": [{"d": "11-04", "r": i + 1}, {"d": "11-13", "r": i + 1}]}
                   for i in range(4)}
        ages = {"0": 0, "1": 11, "2": 12, "3": 24}
        selected = bch.select_new_arrivals(records, history, ages, {}, today=today, age_range=(0, 12))
        self.assertEqual([r.asin for r in selected], ["0", "1"])

    def test_run_writes_new_arrivals_empty_when_history_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            adir = pathlib.Path(tmp) / "articles"
            adir.mkdir()
            out = pathlib.Path(tmp) / "features"
            counts = bch.run(adir, out, top_n=24, min_ivs=0.0, themes=[], age_hubs=[], today=date(2026, 11, 14))
            data = json.loads((out / "new_arrivals.json").read_text(encoding="utf-8"))
            self.assertEqual(data["top"], [])
            self.assertEqual(data["age"], {})
            self.assertEqual(counts["new_arrivals_top"], 0)


class XmasScoreTest(unittest.TestCase):
    """navi-brain#166 F10: クリスマスページ 1 件の採点 (診断の scoreItem と同じ配点)。"""

    PAGE3 = bch.XMAS_PAGES["xmas-age-3"]  # lo=36, hi=47

    def test_age_tiers(self):
        rec = _rec("A", 4.5, 80, 5000)
        exact = bch.xmas_score(rec, 36, self.PAGE3)
        one_below = bch.xmas_score(rec, 24, self.PAGE3)
        two_below = bch.xmas_score(rec, 12, self.PAGE3)
        self.assertAlmostEqual(exact, 20 + 14 + 80 * 0.45)
        self.assertAlmostEqual(one_below, 14 + 14 + 80 * 0.45)
        self.assertAlmostEqual(two_below, 6 + 14 + 80 * 0.45)

    def test_excludes_older_and_too_young(self):
        rec = _rec("A", 4.5, 80, 5000)
        self.assertIsNone(bch.xmas_score(rec, 48, self.PAGE3))   # 対象年齢がその年齢より上
        self.assertIsNone(bch.xmas_score(rec, 11, self.PAGE3))   # 36-24 より幼い
        self.assertIsNone(bch.xmas_score(rec, None, self.PAGE3))

    def test_price_gate_and_tier(self):
        self.assertIsNone(bch.xmas_score(_rec("A", 4.5, 80, None), 36, self.PAGE3))
        self.assertIsNone(bch.xmas_score(_rec("A", 4.5, 80, 0), 36, self.PAGE3))
        self.assertIsNone(bch.xmas_score(_rec("A", 4.5, 80, 10001), 36, self.PAGE3))
        self.assertIsNotNone(bch.xmas_score(_rec("A", 4.5, 80, 10000), 36, self.PAGE3))
        cheap = bch.xmas_score(_rec("A", 4.5, 80, 2999), 36, self.PAGE3)
        self.assertAlmostEqual(cheap, 20 + 7 + 80 * 0.45)


class SelectXmasItemsTest(unittest.TestCase):
    PAGE3 = bch.XMAS_PAGES["xmas-age-3"]

    def _pool(self, n, prefix="X", ivs100=90):
        recs = [_rec(f"{prefix}{i:02d}", 4.5, ivs100 - i, 5000) for i in range(n)]
        for r in recs:
            r.name = f"ユニークな商品 {r.asin}"
        return recs

    def test_brand_cap_and_fill_back(self):
        recs = self._pool(4)
        mm = {r.asin: 36 for r in recs}
        brands = {r.asin: "lego" for r in recs}
        got = bch.select_xmas_items(recs, mm, brands, self.PAGE3, min_ivs=0.0, top_n=3)
        # 同じメーカーは 2 件まで。ほかに候補が無いときだけ 3 件目を戻す
        self.assertEqual([r.asin for r in got], ["X00", "X01", "X02"])
        more = recs + [_rec("Y00", 4.5, 50, 5000)]
        more[-1].name = "べつの商品 Y00"
        mm["Y00"] = 36
        got = bch.select_xmas_items(more, mm, brands, self.PAGE3, min_ivs=0.0, top_n=3)
        self.assertEqual([r.asin for r in got], ["X00", "X01", "Y00"])

    def test_same_product_listed_twice_is_deduped(self):
        a = _rec("A", 4.5, 90, 5000)
        a.name = "ナーフ エリート2.0 エコー CS-10"
        b = _rec("B", 4.5, 90, 5100)
        b.name = "ナーフ エリート2.0 エコー CS-10"
        c = _rec("C", 4.5, 80, 5000)
        c.name = "べつの商品"
        mm = {"A": 36, "B": 36, "C": 36}
        got = bch.select_xmas_items([a, b, c], mm, {}, self.PAGE3, min_ivs=0.0)
        self.assertEqual([r.asin for r in got], ["A", "C"])

    def test_at_most_half_from_age_hub_top(self):
        hub = self._pool(10, prefix="H", ivs100=99)
        others = self._pool(10, prefix="O", ivs100=70)
        mm = {r.asin: 36 for r in hub + others}
        got = bch.select_xmas_items(hub + others, mm, {}, self.PAGE3, min_ivs=0.0,
                                    hub_top={r.asin for r in hub})
        asins = [r.asin for r in got]
        self.assertEqual(len(asins), bch.XMAS_TOP_N)
        self.assertEqual(sum(a.startswith("H") for a in asins), bch.XMAS_MAX_FROM_HUB)
        # 並びは採点順のまま (年齢 hub の上位が先頭に残る)
        self.assertEqual(asins[:6], ["H00", "H01", "H02", "H03", "H04", "H05"])

    def test_min_ivs_floor(self):
        low = _rec("L", 3.0, 99, 5000)
        mm = {"L": 36}
        self.assertEqual(bch.select_xmas_items([low], mm, {}, self.PAGE3, min_ivs=3.8), [])


class BuildXmasPagesTest(unittest.TestCase):
    """歯止め: 件数不足・年齢 hub との重複・クリスマスページどうしの重複。"""

    def _recs(self, n, prefix, mm_value, mm, ivs100=90):
        out = []
        for i in range(n):
            r = _rec(f"{prefix}{i:02d}", 4.5, ivs100 - i, 5000)
            r.name = f"商品 {prefix}{i:02d} のなまえ"
            mm[r.asin] = mm_value
            out.append(r)
        return out

    def test_too_few_items_is_skipped(self):
        mm = {}
        recs = self._recs(bch.XMAS_MIN_ITEMS - 1, "A", 36, mm)
        accepted, skipped = bch.build_xmas_pages(recs, mm, {}, {}, min_ivs=0.0)
        self.assertNotIn("xmas-age-3", accepted)
        self.assertTrue(skipped["xmas-age-3"].startswith("too_few"))

    def test_overlap_with_age_hub_is_skipped(self):
        # 年齢 hub の上位が 6 件、それ以外が 2 件しかない → 8 件中 6 件 (75%) が同じ。
        # #214 で下限を 12 件にしてからは、hub から 6 件まで (XMAS_MAX_FROM_HUB) の上限があるので
        # 実際には 5 割を超えない。下限を 8 件に戻したときにも歯止めが効くことをここで見る
        mm = {}
        hub = self._recs(10, "H", 36, mm, ivs100=99)
        others = self._recs(2, "O", 36, mm, ivs100=70)
        with mock.patch.object(bch, "XMAS_MIN_ITEMS", 8):
            accepted, skipped = bch.build_xmas_pages(
                hub + others, mm, {}, {"age-3": {r.asin for r in hub}}, min_ivs=0.0)
        self.assertNotIn("xmas-age-3", accepted)
        self.assertTrue(skipped["xmas-age-3"].startswith("overlap_hub: age-3"))

    def test_overlap_between_xmas_pages_keeps_the_first(self):
        # 4歳〜 の商品しか無いと、4歳と 5歳のページが同じ 12 件になる → 5歳は作らない
        mm = {}
        recs = self._recs(14, "F", 48, mm)
        accepted, skipped = bch.build_xmas_pages(recs, mm, {}, {}, min_ivs=0.0)
        self.assertIn("xmas-age-4", accepted)
        self.assertEqual(skipped["xmas-age-5"], "overlap_xmas: xmas-age-4 100%")

    def test_distinct_pages_are_all_built(self):
        mm = {}
        recs = []
        genders = {}
        for key, page in bch.XMAS_PAGES.items():
            mine = self._recs(12, key.replace("-", "")[-6:], page["lo"], mm)
            if page["kind"] == "gender":
                genders.update({r.asin: frozenset({page["gender"]}) for r in mine})
            recs += mine
        accepted, skipped = bch.build_xmas_pages(recs, mm, {}, {}, min_ivs=0.0, genders=genders)
        self.assertEqual(skipped, {})
        # 小学生のまとめ (school) は学年ページから作るので build_xmas_pages では選ばない
        self.assertEqual(list(accepted), [k for k, p in bch.XMAS_PAGES.items() if p["kind"] != "school"])


class BuildBirthdayPagesTest(unittest.TestCase):
    """誕生日 × 年齢のページ (2026-12-03): クリスマスページと同じ選び方で、同じ年齢のクリスマスページとは 7 件まで。"""

    def _recs(self, n, prefix, mm_value, mm, ivs100=90):
        return BuildXmasPagesTest._recs(self, n, prefix, mm_value, mm, ivs100)

    def test_shared_with_xmas_is_capped(self):
        mm = {}
        recs = self._recs(20, "B", 12, mm)
        xmas = {r.asin for r in recs[:15]}  # スコアの高い 15 件はクリスマスページと同じ
        accepted, skipped = bch.build_birthday_pages(recs, mm, {}, {}, {"xmas-age-1": xmas}, min_ivs=0.0)
        items = accepted["birthday-age-1"]
        self.assertEqual(len(items), bch.XMAS_MIN_ITEMS)
        self.assertEqual(sum(1 for r in items if r.asin in xmas), bch.BDAY_XMAS_SHARED_MAX)

    def test_too_few_without_xmas_items(self):
        # クリスマスページと同じ 15 件のほかに 3 件しかない → 7 + 3 = 10 件で作らない
        mm = {}
        recs = self._recs(18, "C", 24, mm)
        xmas = {r.asin for r in recs[:15]}
        accepted, skipped = bch.build_birthday_pages(recs, mm, {}, {}, {"xmas-age-2": xmas}, min_ivs=0.0)
        self.assertNotIn("birthday-age-2", accepted)
        self.assertEqual(skipped["birthday-age-2"], f"too_few: 10 < {bch.XMAS_MIN_ITEMS}")

    def test_overlap_between_birthday_pages_keeps_the_first(self):
        mm = {}
        recs = self._recs(14, "F", 48, mm)
        accepted, skipped = bch.build_birthday_pages(recs, mm, {}, {}, {}, min_ivs=0.0)
        self.assertIn("birthday-age-4", accepted)
        self.assertEqual(skipped["birthday-age-5"], "overlap: birthday-age-4 100%")

    def test_run_writes_pages_and_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            adir = pathlib.Path(tmp) / "articles"
            adir.mkdir()
            for i in range(30):
                asin = f"B0BDAY1{i:03d}"
                doc = {
                    "slug": asin, "title": "t",
                    "persona_fit": {"age_range": "1歳〜"},
                    "product": {"asin": asin, "name": f"一歳のおもちゃ {chr(0x30A2 + i)}号",
                                "brand": f"メーカー{i}", "ivs_score": 4.5,
                                "best_price": 4000, "best_platform": "amazon",
                                "prices": {"amazon": {"url": f"https://amazon/{asin}"}}},
                }
                (adir / f"2026-06-01-{asin}.json").write_text(
                    json.dumps(doc, ensure_ascii=False), encoding="utf-8")
            out = pathlib.Path(tmp) / "features"
            # クリスマスページを作らない呼び方: 1歳の年齢 hub の上位 24 件から 6 件 + 残り 6 件で 12 件
            counts = bch.run(adir, out, top_n=24, min_ivs=0.0, themes=[], age_hubs=[], xmas=False,
                             family_games=False, history_path=pathlib.Path(tmp) / "none.json")
            files = {p.name for p in out.glob("birthday-*.json")}
            page1 = json.loads((out / "birthday-age-1.json").read_text(encoding="utf-8"))
            index = json.loads((out / "birthday_index.json").read_text(encoding="utf-8"))
        self.assertEqual(files, {f"{k}.json" for k in bch.BDAY_PAGES})
        self.assertEqual(counts["birthday-age-1"], 12)
        self.assertEqual(page1["occasion"], "誕生日")
        self.assertIn("xmas_page", page1)
        self.assertNotIn("xmas_url", page1)  # クリスマスページが無ければリンクしない
        # 2歳のページも「1 歳下から」の品で作れる (1歳のページとは 6 割未満の重なり)。作ったページだけ載る
        self.assertEqual([r["key"] for r in index], ["birthday-age-1", "birthday-age-2"])
        self.assertEqual(index[0], {"key": "birthday-age-1", "label": "1歳", "hub": "age-1",
                                    "url": "/birthday-age-1/", "age": "1"})

    def test_birthday_false_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            adir = pathlib.Path(tmp) / "articles"
            adir.mkdir()
            out = pathlib.Path(tmp) / "features"
            bch.run(adir, out, top_n=24, min_ivs=0.0, themes=[], age_hubs=[], birthday=False,
                    history_path=pathlib.Path(tmp) / "none.json")
            self.assertFalse((out / "birthday_index.json").exists())


class RunXmasPagesTest(unittest.TestCase):
    def test_writes_all_pages_and_index_of_built_ones(self):
        with tempfile.TemporaryDirectory() as tmp:
            adir = pathlib.Path(tmp) / "articles"
            adir.mkdir()
            for i in range(14):
                asin = f"B0XMAS3{i:03d}"
                doc = {
                    "slug": asin, "title": "t",
                    "persona_fit": {"age_range": "3歳〜"},
                    "product": {"asin": asin, "name": f"三歳のおもちゃ {chr(65 + i)}号",  # 「その1」と「その10」は同じ商品とみなされる
                                "brand": f"メーカー{i}", "ivs_score": 4.5,
                                "best_price": 4000, "best_platform": "amazon",
                                "prices": {"amazon": {"url": f"https://amazon/{asin}"}}},
                }
                (adir / f"2026-06-01-{asin}.json").write_text(
                    json.dumps(doc, ensure_ascii=False), encoding="utf-8")
            out = pathlib.Path(tmp) / "features"
            # 年齢 hub を作らない呼び方でも、比べる相手 (age-3 の上位) は作って比べる
            counts = bch.run(adir, out, top_n=24, min_ivs=0.0, themes=[], age_hubs=[],
                             history_path=pathlib.Path(tmp) / "none.json")
            files = {p.name for p in out.glob("xmas-*.json")}
            page3 = json.loads((out / "xmas-age-3.json").read_text(encoding="utf-8"))
            page0 = json.loads((out / "xmas-age-0.json").read_text(encoding="utf-8"))
            page4_text = (out / "xmas-age-4.json").read_text(encoding="utf-8")
            index = json.loads((out / "xmas_index.json").read_text(encoding="utf-8"))
        self.assertEqual(files, {f"{k}.json" for k in bch.XMAS_PAGES})
        # 14 件すべてが age-3 の上位 24 件に入るので、3歳のページで選べるのは 6 件 → 12 件に届かず作らない
        self.assertEqual(counts["xmas-age-3"], 0)
        self.assertTrue(page3["skipped"].startswith("too_few"))
        self.assertEqual(page3["items"], [])
        self.assertTrue(page0["skipped"].startswith("too_few"))
        # 4歳のページは「1 歳下から」の 3歳〜 の品で 14 件そろう (比べる age-4 の上位とは重ならない)。
        # 5歳・小学生は同じ 14 件になるので、先に作った 4歳と重なって作らない
        self.assertEqual(index, [{"key": "xmas-age-4", "label": "4歳", "hub": "age-4",
                                  "url": "/xmas-age-4/", "kind": "age", "age": "4"}])
        self.assertEqual(counts["xmas-age-4"], 14)
        page4 = json.loads(page4_text)
        # navi-brain#214: 作ったページには付加情報が付く (作らないページには付かない)
        self.assertIn("xmas_page", page4)
        self.assertTrue(all("xmas" in it for it in page4["items"]))
        self.assertNotIn("xmas_page", page3)

    def test_generated_age_hub_is_used_for_the_cap(self):
        """年齢 hub を作る通常の呼び方でも、作った age-3 の上位と比べて 3歳のページを作らない。"""
        with tempfile.TemporaryDirectory() as tmp:
            adir = pathlib.Path(tmp) / "articles"
            adir.mkdir()
            for i in range(14):
                asin = f"B0XMAS3{i:03d}"
                doc = {
                    "slug": asin, "title": "t",
                    "persona_fit": {"age_range": "3歳〜"},
                    "product": {"asin": asin, "name": f"三歳のおもちゃ {chr(65 + i)}号",
                                "brand": f"メーカー{i}", "ivs_score": 4.5,
                                "best_price": 4000, "best_platform": "amazon",
                                "prices": {"amazon": {"url": f"https://amazon/{asin}"}}},
                }
                (adir / f"2026-06-01-{asin}.json").write_text(
                    json.dumps(doc, ensure_ascii=False), encoding="utf-8")
            out = pathlib.Path(tmp) / "features"
            counts = bch.run(adir, out, top_n=24, min_ivs=0.0, themes=[], age_hubs=["age-3"],
                             history_path=pathlib.Path(tmp) / "none.json")
            page3 = json.loads((out / "xmas-age-3.json").read_text(encoding="utf-8"))
        self.assertEqual(counts["age-3"], 14)
        self.assertEqual(counts["xmas-age-3"], 0)
        # 14 件あっても、age-3 の上位から選べるのは XMAS_MAX_FROM_HUB (6) 件まで
        self.assertEqual(page3["skipped"], f"too_few: {bch.XMAS_MAX_FROM_HUB} < {bch.XMAS_MIN_ITEMS}")

    def test_xmas_false_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            adir = pathlib.Path(tmp) / "articles"
            adir.mkdir()
            out = pathlib.Path(tmp) / "features"
            bch.run(adir, out, top_n=24, min_ivs=0.0, themes=[], age_hubs=[], xmas=False,
                    history_path=pathlib.Path(tmp) / "none.json")
            self.assertFalse((out / "xmas_index.json").exists())




def _crec(asin, ivs_100, price, *, brand=None, age=None, availability=None):
    rec = _rec(asin, ivs_100 / 20, ivs_100, price)
    rec.brand = brand
    rec.age_min_months = age
    rec.availability = availability
    rec.reason = f"reason-{asin}"
    return rec


class CompareTableTest(unittest.TestCase):
    """#165 T8: 年齢 hub 冒頭の予算別比較表。"""

    def test_bands_follow_cospa_edges(self):
        # 帯の境目は /cospa/ の価格帯 (PRICE_BANDS) の境目と一致する
        from build_feature_lists import PRICE_BANDS
        edges = {b["price_min"] for b in PRICE_BANDS}
        for band in bch.COMPARE_BANDS:
            self.assertIn(band["price_min"], edges)
        self.assertEqual([b["key"] for b in bch.COMPARE_BANDS],
                         ["lt3000", "3000-5000", "5000-10000", "10000plus"])
        self.assertEqual(bch.COMPARE_BANDS[0]["price_max"], 2999)
        self.assertEqual(bch.COMPARE_BANDS[1]["price_min"], 3000)

    def test_band_split_order_and_cap(self):
        recs = [
            _crec("A", 90, 1000), _crec("B", 95, 2999), _crec("C", 80, 500),
            _crec("D", 70, 1500),                       # 帯の 4 件目 = 落ちる
            _crec("E", 85, 3000), _crec("F", 88, 4999),
            _crec("G", 99, 20000),
        ]
        mm = {r.asin: 12 for r in recs}
        sec = bch.build_compare_section(recs, mm, 12, 24, min_ivs=0.0)
        # 5000-10000 は該当なしで出さない
        self.assertEqual([b["key"] for b in sec["bands"]],
                         ["lt3000", "3000-5000", "10000plus"])
        self.assertEqual([i["asin"] for i in sec["bands"][0]["items"]], ["B", "A", "C"])
        self.assertEqual([i["asin"] for i in sec["bands"][1]["items"]], ["F", "E"])
        self.assertEqual(sec["count"], 6)
        first = sec["bands"][0]["items"][0]
        self.assertEqual(first["url_internal"], "/products/b/")
        self.assertEqual(first["reason"], "reason-B")
        self.assertEqual(first["best_price"], 2999)

    def test_age_range_price_and_stock_gates(self):
        recs = [
            _crec("A", 90, 1000), _crec("B", 89, 1100), _crec("C", 88, 1200),
            _crec("D", 87, 3500), _crec("E", 86, 3600),
            _crec("OUT", 99, 1000),                     # 年齢が範囲外
            _crec("NOP", 99, None),                     # 価格なし
            _crec("SOLD", 99, 3700, availability="在庫切れ"),
            _crec("LOW", 10, 3800),                     # min_ivs 未満
        ]
        mm = {r.asin: 12 for r in recs}
        mm["OUT"] = 24
        sec = bch.build_compare_section(recs, mm, 12, 24, min_ivs=3.0)
        asins = [i["asin"] for b in sec["bands"] for i in b["items"]]
        self.assertEqual(asins, ["A", "B", "C", "D", "E"])

    def test_too_few_items_hides_table(self):
        recs = [_crec(x, 90, 1000 + i * 3000) for i, x in enumerate("ABCD")]
        mm = {r.asin: 12 for r in recs}
        self.assertIsNone(bch.build_compare_section(recs, mm, 12, 24, min_ivs=0.0))
        self.assertIsNone(bch.build_compare_table(recs, mm, bch.AGE_HUBS["age-1"], min_ivs=0.0))
        recs.append(_crec("E", 90, 1000))
        mm["E"] = 12
        table = bch.build_compare_table(recs, mm, bch.AGE_HUBS["age-1"], min_ivs=0.0)
        self.assertEqual(len(table["sections"]), 1)
        self.assertIsNone(table["sections"][0]["label"])
        self.assertEqual(table["sections"][0]["count"], 5)

    def test_brand_spread_within_band(self):
        recs = [
            _crec("L1", 99, 1000, brand="レゴ"), _crec("L2", 98, 1000, brand="レゴ"),
            _crec("L3", 97, 1000, brand="レゴ"), _crec("X", 80, 1000, brand="X社"),
            _crec("N", 70, 1000),
        ]
        mm = {r.asin: 30 for r in recs}
        sec = bch.build_compare_section(recs, mm, 24, 36, min_ivs=0.0, min_items=1)
        self.assertEqual([i["asin"] for i in sec["bands"][0]["items"]], ["L1", "X", "N"])
        # メーカーが足りなければ埋め戻す
        sec = bch.build_compare_section(recs[:3], mm, 24, 36, min_ivs=0.0, min_items=1)
        self.assertEqual([i["asin"] for i in sec["bands"][0]["items"]], ["L1", "L2", "L3"])

    def test_age4_hub_splits_four_and_five(self):
        recs, mm = [], {}
        for i in range(6):
            r4 = _crec(f"F{i}", 90 - i, 1000 + i * 1000, age=48)
            r5 = _crec(f"V{i}", 90 - i, 1000 + i * 1000, age=60)
            recs += [r4, r5]
            mm[r4.asin], mm[r5.asin] = 48 + i, 60 + i
        recs.append(_crec("SIX", 99, 1000, age=72))
        mm["SIX"] = 72
        table = bch.build_compare_table(recs, mm, bch.AGE_HUBS["age-4"], min_ivs=0.0)
        self.assertEqual([s["label"] for s in table["sections"]],
                         ["4歳向け", "5歳（年長）向け"])
        four = {i["asin"] for b in table["sections"][0]["bands"] for i in b["items"]}
        five = {i["asin"] for b in table["sections"][1]["bands"] for i in b["items"]}
        self.assertEqual(len(four), 6)
        self.assertTrue(all(a.startswith("F") for a in four))
        self.assertEqual(len(five), 6)
        self.assertTrue(all(a.startswith("V") for a in five))

    def test_age4_drops_thin_section(self):
        recs = [_crec(f"F{i}", 90, 1000 + i * 1500) for i in range(6)]
        mm = {r.asin: 50 for r in recs}
        recs.append(_crec("V", 90, 1000))
        mm["V"] = 61
        table = bch.build_compare_table(recs, mm, bch.AGE_HUBS["age-4"], min_ivs=0.0)
        self.assertEqual([s["label"] for s in table["sections"]], ["4歳向け"])

    def test_end_to_end_uses_daily_price(self):
        """表の価格は日次観測で上書きした best_price。記事 JSON の価格ではない。"""
        from datetime import datetime, timezone
        with tempfile.TemporaryDirectory() as tmp:
            adir = pathlib.Path(tmp) / "articles"
            adir.mkdir()
            per = pathlib.Path(tmp) / "per_asin"
            for i in range(6):
                asin = f"B0CMP0000{i}"
                price = {4: 12000, 5: 6000}.get(i, 2000)
                doc = {
                    "slug": f"cmp-{i}",
                    "title": "1歳のおもちゃ",
                    # カードと同じく target_age を優先する (persona_fit だけなら 3 歳 hub)
                    "persona_fit": {"age_range": "3歳〜"},
                    "product": {
                        "asin": asin, "name": f"toy{i}", "brand": f"brand{i}",
                        "target_age": "1歳〜",
                        "ivs_score": 4.5, "best_price": price, "best_platform": "Amazon",
                        "prices": {"amazon": {"url": f"https://amazon/{asin}", "price": price}},
                    },
                }
                (adir / f"2026-06-01-{asin}.json").write_text(
                    json.dumps(doc, ensure_ascii=False), encoding="utf-8")
            d = per / "B0CMP00000"
            d.mkdir(parents=True)
            (d / "amazon.json").write_text(json.dumps({
                "asin": "B0CMP00000",
                "fetched_at": datetime.now(timezone.utc).isoformat(),
                "item": {"asin": "B0CMP00000", "price": 4500},
            }), encoding="utf-8")
            out = pathlib.Path(tmp) / "features"
            bch.run(adir, out, top_n=24, min_ivs=0.0, themes=[],
                    age_hubs=["age-1", "age-3"], per_asin_dir=per,
                    history_path=pathlib.Path(tmp) / "none.json")
            data = json.loads((out / "age-1.json").read_text(encoding="utf-8"))
            age3 = json.loads((out / "age-3.json").read_text(encoding="utf-8"))
        self.assertEqual(age3["count"], 0)
        self.assertNotIn("compare_table", age3)
        self.assertEqual(data["count"], 6)
        bands = {b["key"]: b for b in data["compare_table"]["sections"][0]["bands"]}
        moved = bands["3000-5000"]["items"]
        self.assertEqual([i["asin"] for i in moved], ["B0CMP00000"])
        self.assertEqual(moved[0]["best_price"], 4500)
        self.assertEqual(moved[0]["age_min_months"], 12)
        self.assertEqual(len(bands["lt3000"]["items"]), 3)




class ThemeSectionsTest(unittest.TestCase):
    """navi-brain#211: テーマ hub の年齢・遊び方の節。"""

    def _pool(self):
        recs = []
        # 1 歳 3 件・3 歳 2 件・6 歳 1 件 (6 歳は 1 件なので節にしない)
        for i, (mm, types) in enumerate([(12, ["blocks"]), (12, ["puzzle"]), (18, ["blocks"]),
                                         (36, ["puzzle"]), (40, ["blocks"]), (80, ["games"])]):
            r = _rec(f"B0TEST{i:04d}", 4.0, 90 - i, 1000)
            r.age_min_months = mm
            recs.append((r, types))
        return [r for r, _ in recs], {r.asin: t for r, t in recs}

    def test_age_and_type_sections(self):
        pool, types_of = self._pool()
        out = bch.theme_sections(pool, {}, types_of)
        ages = {s["key"]: s for s in out["age_sections"]}
        self.assertEqual(set(ages), {"age-1", "age-3"})
        self.assertEqual(ages["age-1"]["count"], 3)
        # 並びはプールの順 (スコア順)
        self.assertEqual([i["asin"] for i in ages["age-1"]["items"]],
                         ["B0TEST0000", "B0TEST0001", "B0TEST0002"])
        types = [s["key"] for s in out["type_sections"]]
        self.assertEqual(types, ["blocks", "puzzle"])  # games は 1 件で出さない・多い順

    def test_type_covering_most_of_pool_is_dropped(self):
        pool, _ = self._pool()
        types_of = {r.asin: ["stem"] + (["blocks"] if i < 2 else ["puzzle"] if i < 4 else [])
                    for i, r in enumerate(pool)}
        out = bch.theme_sections(pool, {}, types_of)
        # stem は全件に付くので節にしない。残りは blocks / puzzle の 2 つ
        self.assertEqual([s["key"] for s in out["type_sections"]], ["blocks", "puzzle"])

    def test_single_kind_hides_whole_axis(self):
        pool, types_of = self._pool()
        only_one_age = [r for r in pool if r.age_min_months < 24]
        out = bch.theme_sections(only_one_age, {}, {r.asin: types_of[r.asin] for r in only_one_age})
        self.assertEqual(out["age_sections"], [])  # 1 区切りだけでは選び分けにならない

    def test_mm_index_fallback_and_limit(self):
        recs = [_rec(f"B0LIM{i:05d}", 4.0, 90 - i, 1000) for i in range(6)]
        mm = {r.asin: (12 if i < 5 else 40) for i, r in enumerate(recs)}
        mm[recs[5].asin] = 40
        recs.append(_rec("B0LIM99999", 4.0, 10, 1000))
        mm["B0LIM99999"] = 44
        out = bch.theme_sections(recs, mm, {})
        a1 = [s for s in out["age_sections"] if s["key"] == "age-1"][0]
        self.assertEqual(a1["count"], 5)
        self.assertEqual(len(a1["items"]), bch.THEME_AGE_SECTION_MAX)


if __name__ == "__main__":
    unittest.main()


def test_craft_summer_groups_splits_experiment_and_craft():
    # navi-brain#218 T3: 夏の節の区分け。実験を先に取り、どちらでもない物は載せない
    class _R:
        def __init__(self, asin, name, reason=None):
            self.asin, self.name, self.reason = asin, name, reason

    groups = bch.craft_summer_groups([
        _R("A1", "学研の科学 水素エネルギーロケット"),
        _R("A2", "アーテック 手回し発電組立キット"),
        _R("A3", "はじめてのダンボール工作キット"),
        _R("A4", "どこでも手あらい！", "工作好きには推せる"),
        _R("A5", "Nite Lite", "寝る前に"),
    ])
    assert groups == {"experiment": ["A1", "A2"], "craft": ["A3", "A4"]}


def test_craft_summer_groups_caps_each_group():
    class _R:
        def __init__(self, i):
            self.asin, self.name, self.reason = f"C{i}", "工作キット", None

    groups = bch.craft_summer_groups([_R(i) for i in range(10)])
    assert len(groups["craft"]) == bch.CRAFT_SUMMER_MAX
