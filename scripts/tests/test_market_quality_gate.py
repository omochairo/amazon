"""build_post._matched_passes_quality の閾値ガードのユニットテスト。

Issue #1072 Phase 3-B (2026-05-31): jan_unknown 58 ASIN を救済するため
price band を [0.5, 2.0] → [0.4, 2.5], coverage を 0.7 → 0.5 に緩和した。
dry-run (scripts/analyze_threshold_relaxation.py) の救済候補 25 件のうち
代表ケースをテストで pin して、将来の閾値 drift を検知する。
"""

from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

THIS_DIR = os.path.dirname(os.path.abspath(__file__))
SCRIPTS_DIR = os.path.dirname(THIS_DIR)
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import build_post  # noqa: E402
import fetch_cross_search  # noqa: E402
import market_prices  # noqa: E402
import refresh_shop_prices  # noqa: E402
import xmas_page  # noqa: E402


class MarketQualityGateConstantsTest(unittest.TestCase):
    """Pin the relaxed preset (#1072 Phase 3-B)."""

    def test_price_band_low(self):
        self.assertEqual(build_post._MARKET_PRICE_BAND_LOW, 0.4)

    def test_price_band_high(self):
        self.assertEqual(build_post._MARKET_PRICE_BAND_HIGH, 2.5)

    def test_coverage_ratio(self):
        self.assertEqual(build_post._MARKET_COVERAGE_RATIO, 0.5)


class MatchedPassesQualityTest(unittest.TestCase):
    """Real-world cases from scratch/threshold_relaxation.md."""

    def _check(self, *, title: str, price: int, kw: str, amazon_price: int) -> bool:
        return build_post._matched_passes_quality(
            {"title": title, "price": price, "search_keyword": kw},
            amazon_price,
        )

    # === relax_both で救済される代表ケース (dry-run で確認済) ===

    def test_coverage_050_rescued(self):
        """B097GY576F: WYSWYG 240ピース、cov=0.50 (旧 0.7 で fail)。"""
        self.assertTrue(self._check(
            title="【送料無料】WYSWYG 240ピース創造大きいブロックセット レゴ デュプロ互換",
            price=4899,
            kw="WYSWYG 240ピース創造大きいブロックセット 積み木 -デュプロ/アンパン",
            amazon_price=3041,
        ))

    def test_coverage_067_rescued(self):
        """B09BQMCSFL: ハズブロ ナーフ RD-6、cov=0.67 (旧 0.7 で fail)。"""
        self.assertTrue(self._check(
            title="ハズブロ ナーフ エリート 2.0 コマンダー RD−6",
            price=1775,
            kw="ハズブロ ナーフ RD-6",
            amazon_price=2302,
        ))

    def test_price_ratio_210_rescued(self):
        """B0875FV2BQ: ロンビー、ratio=2.10 (旧 2.0 で fail)。

        実例の題名は【中古】付きだったが、中古の出品は価格帯に関係なく外すように
        なった (test_used_listing_rejected)。ここは価格帯の境界だけを見る。
        """
        self.assertTrue(self._check(
            title="トイオブザイヤー2025受賞 ロンビー (Lon-Bi) 自分でつくる屋内遊具",
            price=6613,
            kw="トイオブザイヤー2025受賞 ロンビー 自分でつくる屋内遊具 室内遊び",
            amazon_price=3149,
        ))

    def test_used_listing_rejected(self):
        """楽天・Yahoo の中古等の出品は、価格帯・題名が合っていても新品の価格に使わない。"""
        self.assertFalse(self._check(
            title="【中古】トイオブザイヤー2025受賞 ロンビー (Lon-Bi) 自分でつくる屋内遊具",
            price=6613,
            kw="トイオブザイヤー2025受賞 ロンビー 自分でつくる屋内遊具 室内遊び",
            amazon_price=3149,
        ))

    def test_reuse_word_in_product_name_is_not_used_listing(self):
        """「リユース」は SDGs の工作キットの商品名にも出るので、それだけでは中古としない。"""
        self.assertTrue(market_prices.is_used_listing("【リユース】積み木セット"))
        self.assertTrue(market_prices.is_used_listing("積み木セット リユース品"))
        self.assertFalse(market_prices.is_used_listing(
            "工作キット SDGsキャッチボールセット 紙工作 エコ サスティナブル リユース ペーパークラフト"))
        self.assertFalse(market_prices.is_used_listing("ベイブレードX ブースター 新品未開封"))

    def test_english_used_word_boundaries(self):
        self.assertTrue(market_prices.is_used_listing("USED品 積み木"))
        self.assertTrue(market_prices.is_used_listing("ＵＳＥＤ 積み木"))  # 全角
        self.assertTrue(market_prices.is_used_listing("Building Blocks (Used)"))
        self.assertFalse(market_prices.is_used_listing("Unused sticker sheet 積み木"))

    # === aggressive only / 旧来通り fail させ続けたい境界 ===

    def test_price_ratio_275_still_rejected(self):
        """B0GFVV4YG9: ratio=2.75 は relax_aggressive のみで pass、本実装では fail のまま。"""
        self.assertFalse(self._check(
            title="Mamimami Home アクティビティキューブ 木製 型はめ モンテッソーリ",
            price=3962,
            kw="Mamimami Home ミニカー 木製",
            amazon_price=1439,
        ))

    def test_price_below_band_rejected(self):
        """0.4x 未満は除外。"""
        self.assertFalse(self._check(
            title="ハズブロ ナーフ エリート 2.0 コマンダー",
            price=399,
            kw="ハズブロ ナーフ コマンダー",
            amazon_price=2302,
        ))

    def test_no_meaningful_tokens_passes(self):
        """汎用語のみの search_keyword は cross-search 側 median band 選出を尊重して pass。"""
        self.assertTrue(self._check(
            title="知育玩具 木製パズル",
            price=2000,
            kw="おもちゃ 知育玩具 木製",  # 全部 _MARKET_GENERIC_TOKENS
            amazon_price=1800,
        ))

    # === 型番ガード (B0CDTQWRN1 reseller false-positive 対策) ===

    def test_rejects_model_number_mismatch(self):
        """B0CDTQWRN1: kw 'E3209' (レジカウンター) vs title はファーマーズマーケット
        (型番 E3209 無し) → 別 SKU の誤マッチとして弾く。"""
        self.assertFalse(self._check(
            title="HAPE ハペ おままごと 3歳 4歳 お店屋さんごっこ ファーマーズマーケット 食べ物 木製 セット バナナ スイカ",
            price=10679,
            kw="Hape おままごとレジカウンター E3209",
            amazon_price=15950,
        ))

    def test_accepts_model_number_present(self):
        """型番が title に存在すれば pass (E0328 が title に在る正規マッチ)。"""
        self.assertTrue(self._check(
            title="おもちゃ Hape ビーズコインドロップス E0328 木製",
            price=3000,
            kw="Hape ビーズコインドロップス E0328",
            amazon_price=3000,
        ))

    def test_single_digit_code_not_treated_as_model(self):
        """RD-6 等の 1 桁コードは型番扱いせず既存 coverage ロジックに委ねる
        (>=2 数字要件で false-trip を避ける regression guard)。"""
        self.assertTrue(self._check(
            title="ハズブロ ナーフ エリート 2.0 コマンダー RD−6",
            price=1775,
            kw="ハズブロ ナーフ RD-6",
            amazon_price=2302,
        ))

    def test_model_number_fullwidth_hyphen_accepted(self):
        """型番 (>=2 数字) の全角ハイフン揺れを吸収して一致判定する。"""
        self.assertTrue(self._check(
            title="トミカ プレミアム TF−12 日産 スカイライン GT-R",
            price=900,
            kw="トミカ プレミアム TF-12 スカイライン",
            amazon_price=880,
        ))


class NonBrandDescriptorGateTest(unittest.TestCase):
    """Issue #1140: brand head だけで通過する FP を非ブランド descriptor 一致で弾く。"""

    def _check(self, *, title: str, price: int, kw: str, amazon_price: int) -> bool:
        return build_post._matched_passes_quality(
            {"title": title, "price": price, "search_keyword": kw},
            amazon_price,
        )

    # === FP として弾くべき Mamimami Home 系 (Issue #1140 リスト) ===

    def test_rejects_mamimami_tissue_vs_pazzle(self):
        """B0DJSB2MPD: kw 'ティッシュ 赤ちゃん' vs 型はめパズル → brand head のみ一致で FP。"""
        self.assertFalse(self._check(
            title="Mamimami Home 型はめ パズル 形合わせ はめ込み 木製 パズルボックス モンテッソーリ",
            price=3944,
            kw="Mamimami Home ティッシュ 赤ちゃん",
            amazon_price=3500,
        ))

    def test_rejects_mamimami_blocks_vs_cube(self):
        """B0DY7C8SKY: kw '積み木 車' vs アクティビティキューブ → 同上 FP。"""
        self.assertFalse(self._check(
            title="Mamimami Home アクティビティキューブ 木製 型はめ モンテッソーリ パズルボックス",
            price=3962,
            kw="Mamimami Home 積み木 車",
            amazon_price=3800,
        ))

    def test_rejects_mamimami_gakki_vs_box(self):
        """B0GFWDGHT9: kw '楽器 木製' vs パズルボックス → FP。"""
        self.assertFalse(self._check(
            title="Mamimami Home パズルボックス 木製 型はめ モンテッソーリ 知育玩具",
            price=3500,
            kw="Mamimami Home 楽器 木製",
            amazon_price=3200,
        ))

    # === 通すべき正常ケース (regression guard) ===

    def test_accepts_when_descriptor_substring_hits(self):
        """正規 Mamimami ティッシュ商品なら descriptor が部分一致して pass。"""
        self.assertTrue(self._check(
            title="Mamimami Home ティッシュボックス 赤ちゃん 引っ張り出す 木製 おもちゃ",
            price=3500,
            kw="Mamimami Home ティッシュ 赤ちゃん",
            amazon_price=3500,
        ))

    def test_accepts_when_no_common_prefix(self):
        """共通 prefix が無ければ既存 coverage gate に委ねる (新ロジックは spurious fail しない)。"""
        self.assertTrue(self._check(
            title="おもちゃ Hape ビーズコインドロップス E0328 木製",
            price=3000,
            kw="Hape ビーズコインドロップス E0328",
            amazon_price=3000,
        ))

    def test_accepts_when_descriptor_empty(self):
        """kw が brand head しか無い場合は descriptor 要件を課さない。"""
        self.assertTrue(self._check(
            title="タカラトミー リカちゃん 公式 グッズ",
            price=2500,
            kw="タカラトミー リカちゃん",  # 2 tokens 全部 prefix
            amazon_price=2500,
        ))

    def test_accepts_suffix_variation_via_bidirectional(self):
        """suffix 揺れ (タッチペン vs タッチペン付) を双方向 substring で吸収する。"""
        self.assertTrue(self._check(
            title="BabyBus はじめてのちいくずかん 日本語 英語 中国語 タッチペン 音楽再生 知育玩具",
            price=8000,
            kw="BabyBus はじめてのちいくずかん タッチペン付",
            amazon_price=8000,
        ))

    def test_accepts_html_entity_decoded(self):
        """title の &amp; を & に decode してから比較する (パイロット ペン2本&スタンプセット)。"""
        self.assertTrue(self._check(
            title="パイロット スイスイおえかき カラフルシート ペン2本&amp;スタンプセット 知育玩具",
            price=3000,
            kw="パイロット スイスイおえかき カラフルシート ペン2本&スタンプセット",
            amazon_price=3000,
        ))

    def test_accepts_middle_dot_variation(self):
        """半角中黒 ･ と全角中黒 ・ を同一視 (トイ・ストーリー)。"""
        self.assertTrue(self._check(
            title="タカラトミー トミカプレミアム トイ・ストーリー ピザ・プラネット トラック",
            price=2000,
            kw="タカラトミー トミカプレミアム トイ･ストーリー ピザ･プラネット",
            amazon_price=2000,
        ))



class ModelNumberSeparatorTest(unittest.TestCase):
    """型番の区切り違いで正しいマッチを落とさないこと (#5490 調査)。

    楽天/Yahoo は Amazon と型番の区切りを変えて載せる。旧実装は型番ガードだけが
    空白/ハイフンを除去して比較し、meaningful token の件数カウントは除去せずに
    比較していたため、**同じ関数の中で同じ型番が「ガードでは一致・件数では不一致」**
    になり、正しいマッチが verified=False へ落ちていた。

    実測 (2026-08-19): 未検証リンク 864 件のうち 9 件がこれ。いずれも目視で同一商品、
    逆に落ちるものは 0 件だった。下記は実データから採った代表ケース。
    """

    def _matched(self, title, price, keyword):
        return {"title": title, "price": price, "search_keyword": keyword}

    def test_space_inserted_model_number(self):
        # SMX310 (Amazon) vs "SMX 310" (楽天/Yahoo)
        self.assertTrue(build_post._matched_passes_quality(
            self._matched(
                "SMART MAX スマートマックス ビルド スタータープラス 30ピース SMX 310",
                8778, "スマートマックス 幼児向け SMX310"),
            5038,
        ))

    def test_hyphen_dropped_model_number(self):
        # CH-060 (Amazon) vs "CH060" (楽天)
        self.assertTrue(build_post._matched_passes_quality(
            self._matched(
                "じぶんでキラッ！クルッ！ドーム CH060 対象年齢4か月以上 知育玩具",
                3100, "ピープル じぶんでキラッ CH-060"),
            2864,
        ))

    def test_fullwidth_minus_and_prefix_in_title(self):
        # 6381254A (Amazon) vs "CN−6381254−A" (全角マイナス + prefix)
        self.assertTrue(build_post._matched_passes_quality(
            self._matched(
                "セイカ　 パズル80Pスミッコグラシ CN−6381254−A 4901771315446",
                566, "サンスター文具 パズル80P 6381254A"),
            445,
        ))

    def test_different_model_number_still_rejected(self):
        # 区切り違いを吸収しても、別 SKU は従来どおり落とす
        self.assertFalse(build_post._matched_passes_quality(
            self._matched(
                "SMART MAX スマートマックス アニマルトレイン 22ピース SMX 410",
                6798, "スマートマックス 幼児向け SMX310"),
            5038,
        ))

    def test_compact_helper_is_shared_by_guard_and_count(self):
        # ガードと件数カウントが同じ正規化を使っていること (drift 検知)
        import market_prices
        self.assertEqual(
            market_prices._compact_for_model_match("SMX310"),
            market_prices._compact_for_model_match("smx 310"),
        )
        self.assertEqual(
            market_prices._compact_for_model_match("CN−6381254−A"),
            market_prices._compact_for_model_match("CN6381254A"),
        )


class OtherAsinPriceLinkTest(unittest.TestCase):
    """別の ASIN の出品ページへの価格リンクは表示しない (#9244)。"""

    ASIN = "B0HCTDR9ZN"
    BAD = "https://store.shopping.yahoo.co.jp/shop/s-b0bxslrtpj-20260804.html"

    def _data(self, yahoo):
        return {"product": {"asin": self.ASIN, "name": "木製 積み木", "prices": {
            "amazon": {"price": 2000, "url": "https://www.amazon.co.jp/dp/B0HCTDR9ZN/"},
            "yahoo": yahoo,
        }}}

    def test_matched_other_asin_falls_back_to_search(self):
        data = self._data({})
        matched = {"matched_asin": self.ASIN, "title": "木製 積み木", "price": 2000,
                   "search_keyword": "木製 積み木", "url": self.BAD}
        build_post._attach_market_prices(data, {}, {self.ASIN: matched})
        y = data["product"]["prices"]["yahoo"]
        self.assertTrue(y["is_search"])
        self.assertNotIn("b0bxslrtpj", y["url"])

    def test_article_link_with_other_asin_is_dropped(self):
        # Jules が誤照合の URL を記事に写していた場合も、未検証として残さない
        data = self._data({"price": 2000, "url": self.BAD})
        build_post._attach_market_prices(data, {}, {})
        y = data["product"]["prices"]["yahoo"]
        self.assertTrue(y["is_search"])
        self.assertNotIn("b0bxslrtpj", y["url"])

    def test_article_link_same_asin_kept_unverified(self):
        url = "https://store.shopping.yahoo.co.jp/shop/s-b0hctdr9zn-1.html"
        data = self._data({"price": 2000, "url": url})
        build_post._attach_market_prices(data, {}, {})
        y = data["product"]["prices"]["yahoo"]
        self.assertEqual(y["url"], url)
        self.assertFalse(y["verified"])


class LegoSetNumberTest(unittest.TestCase):
    """品番の違うレゴの出品を、確認済みの価格として出さない (2026-12-15)。"""

    ASIN = "B0DWDGP8DM"
    AMAZON = "レゴ(LEGO) デュプロ デュプロのまち 3in1 どうぶつプルトイ 10448 おもちゃ"
    WRONG = "レゴ(LEGO) デュプロ デュプロのまち 3in1 スタントチャレンジ 10478 おもちゃ"
    PAGE = "https%3A%2F%2Fbooks.rakuten.co.jp%2Frb%2F18609312%2F"

    def _attach(self, shop_title, article_url):
        data = {"product": {"asin": self.ASIN, "name": self.AMAZON, "prices": {
            "amazon": {"price": 4345, "url": "https://www.amazon.co.jp/dp/B0DWDGP8DM/"},
            "rakuten": {"price": 5000, "url": article_url},
        }}}
        matched = {"matched_asin": self.ASIN, "title": shop_title, "price": 5000,
                   "search_keyword": "レゴ デュプロ デュプロのまち 3in1",
                   "url": f"https://hb.afl.rakuten.co.jp/hgc/aaa/?pc={self.PAGE}"}
        build_post._attach_market_prices(data, {self.ASIN: matched}, {})
        return data["product"]["prices"]["rakuten"]

    def test_conflict(self):
        f = market_prices.lego_set_conflict
        self.assertTrue(f(self.AMAZON, self.WRONG))
        self.assertTrue(f("LEGO 60482", "レゴ　６０４８１ ポリストラック"))
        self.assertTrue(f("レゴ 11025", "レゴ 11023おもちゃ"))  # 品番の直後に語が続く
        self.assertFalse(f(self.AMAZON, "レゴジャパン LEGO 10448 デュプロ"))
        self.assertFalse(f(self.AMAZON, "レゴ 10448 10478 2点セット"))
        # 片方に品番が無い・レゴでない・品番でない数字は判定しない
        self.assertFalse(f(self.AMAZON, "レゴ デュプロ どうぶつプルトイ"))
        self.assertFalse(f("BRIO 33773", "BRIO 33512"))
        self.assertFalse(f(self.AMAZON, "レゴ デュプロ 12800円 5702017583310"))
        self.assertFalse(f(self.AMAZON, "レゴ デュプロ ¥12800 11500ピース abc-12345"))
        self.assertFalse(f(self.AMAZON, "LEGO ¥ 12800 11695 pcs 12800(税込)"))
        for same in ("LEGO No.10448", "レゴ 10448-1", "レゴ 10448 本体", "レゴ 10448 12800円"):
            self.assertEqual(market_prices._lego_set_numbers(same), {"10448"}, same)

    def test_same_listing_ignores_affiliate_wrapper(self):
        page = "https://store.shopping.yahoo.co.jp/y-kojima/5702017812540.html"
        wrapped = ("https://ck.jp.ap.valuecommerce.com/servlet/referral?sid=1&pid=2&vc_url="
                   "https%3A%2F%2Fstore.shopping.yahoo.co.jp%2Fy-kojima%2F5702017812540.html")
        self.assertTrue(market_prices.same_listing(page, wrapped))
        self.assertFalse(market_prices.same_listing(page, page.replace("540", "541")))
        self.assertFalse(market_prices.same_listing("", ""))

    def test_feature_page_price_is_dropped(self):
        matched = {"title": self.WRONG, "price": 5000, "search_keyword": "レゴ デュプロ"}
        self.assertEqual(
            market_prices.resolve_price(5000, matched, 4345, self.AMAZON), 0)
        matched["title"] = self.AMAZON
        self.assertEqual(
            market_prices.resolve_price(4900, matched, 4345, self.AMAZON), 5000)

    def test_dropped_price_does_not_stay_as_best_price(self):
        url = f"https://hb.afl.rakuten.co.jp/hgc/bbb/?pc={self.PAGE}"
        data = {"product": {"asin": self.ASIN, "name": self.AMAZON, "best_price": 5000,
                            "best_platform": "楽天市場", "prices": {
            "amazon": {"price": 0, "url": ""}, "rakuten": {"price": 5000, "url": url}}}}
        matched = {"matched_asin": self.ASIN, "title": self.WRONG, "price": 5000,
                   "search_keyword": "レゴ デュプロ", "url": url}
        build_post._attach_market_prices(data, {self.ASIN: matched}, {})
        self.assertEqual(data["product"]["best_price"], 0)

    def test_wrong_set_falls_back_to_search(self):
        # 記事にも同じ出品が写っている (アフィリエイトの ID だけ違う) → 検索リンクにする
        entry = self._attach(
            self.WRONG, f"https://hb.afl.rakuten.co.jp/hgc/bbb/?pc={self.PAGE}&m=x")
        self.assertTrue(entry["is_search"])
        self.assertNotIn("18609312", entry["url"])

    def test_article_link_to_other_listing_is_kept_unverified(self):
        url = "https://item.rakuten.co.jp/shop/10448/"
        entry = self._attach(self.WRONG, url)
        self.assertEqual(entry["url"], url)
        self.assertFalse(entry["verified"])

    def test_same_set_is_verified(self):
        entry = self._attach(self.AMAZON, "")
        self.assertTrue(entry["verified"])
        self.assertEqual(entry["price"], 5000)


class UrlJanConflictTest(unittest.TestCase):
    """商品名での照合で、出品の URL の JAN が違う別商品を確認済みにしない (2026-12-15)。"""

    AMAZON = "タカラトミー ポケモン30周年記念 モンコレ ピカチュウセレクション つづくピカチュウ"
    SHOP = "ポケモン30周年記念 モンコレ ピカチュウセレクション えらぶピカチュウ"
    JAN = "4904810074847"
    OTHER = "4904810074830"

    def _matched(self, code, title=None, **over):
        page = f"https%3A%2F%2Fstore.shopping.yahoo.co.jp%2Fshop%2F{code}.html"
        return {"matched_asin": "B0HPF23NHB", "title": title or self.SHOP, "price": 715,
                "search_keyword": "ポケモン30周年記念 モンコレ ピカチュウセレクション",
                "jan_code": self.JAN, "_match_method": "text",
                "url": f"https://ck.jp.ap.valuecommerce.com/servlet/referral?sid=1&vc_url={page}",
                **over}

    def _conflict(self, *args, amazon=None, **over):
        return market_prices.url_jan_conflict(self._matched(*args, **over), amazon or self.AMAZON)

    def test_other_jan_fails_the_gate(self):
        f = market_prices.matched_passes_quality
        self.assertFalse(f(self._matched(self.OTHER), 715, amazon_title=self.AMAZON))
        self.assertTrue(f(self._matched(self.JAN), 715, amazon_title=self.AMAZON))
        self.assertTrue(f(self._matched("abc-001"), 715, amazon_title=self.AMAZON))

    def test_not_judged(self):
        self.assertFalse(self._conflict(self.OTHER, _match_method="jan"))  # 旧 JAN の URL が多い
        self.assertFalse(self._conflict(self.OTHER, jan_code=""))
        self.assertFalse(self._conflict("4904810074831"))  # チェックディジットが合わない
        self.assertFalse(self._conflict("9784344792180"))  # 本の ISBN
        self.assertFalse(self._conflict("261439675263"))   # 12 桁の商品番号
        self.assertFalse(self._conflict("0848850121496", jan_code="848850121496"))  # UPC-A

    def test_shared_product_code_is_same_product(self):
        self.assertFalse(self._conflict(
            "8854740051059", "ダンシングアリゲーター 5105 プラントイ",
            amazon="プラントイPLANTOYS 5105 ダンシングアリゲーター", jan_code="3070900095076"))
        # 西暦は品番ではない
        self.assertTrue(self._conflict(
            "4905330105950", "三英貿易 2027年干支 ひつじもっち",
            amazon="三英貿易 2027年干支 めりまる", jan_code="4905330105936"))

    def test_quantity_is_not_a_product_code(self):
        for unit in ("1000ピース", "1000 ピース", "1000問", "1000円"):
            self.assertTrue(self._conflict(
                self.OTHER, f"ジグソーパズル {unit} えらぶピカチュウ",
                amazon=f"ジグソーパズル {unit} つづくピカチュウ"), unit)

    def test_bad_input_is_not_judged(self):
        self.assertFalse(self._conflict(self.OTHER, jan_code="4904810-07484"))
        self.assertFalse(self._conflict(self.OTHER, jan_code=None))
        self.assertFalse(market_prices.url_jan_conflict(self._matched(self.OTHER), ""))
        self.assertFalse(market_prices.url_jan_conflict({}, self.AMAZON))

    def test_copied_price_is_dropped_too(self):
        matched = self._matched(self.OTHER)
        self.assertEqual(market_prices.resolve_price(715, matched, 715, self.AMAZON), 0)
        data = {"product": {"asin": "B0HPF23NHB", "name": self.AMAZON, "prices": {
            "amazon": {"price": 715, "url": "https://www.amazon.co.jp/dp/B0HPF23NHB/"},
            "yahoo": {"price": 715, "url": matched["url"]}}}}
        build_post._attach_market_prices(data, {}, {"B0HPF23NHB": matched})
        entry = data["product"]["prices"]["yahoo"]
        self.assertTrue(entry["is_search"])
        self.assertNotIn(self.OTHER, entry["url"])


class ListingRejectsTest(unittest.TestCase):
    """別の商品と確かめた出品は、JAN の照合でも確認済みにしない (2026-12-15)。"""

    ASIN = "B0TESTREJ1"
    PAGE = "https://item.rakuten.co.jp/shop/amiibo/"
    WRAPPED = "https://hb.afl.rakuten.co.jp/hgc/aaa/?pc=https%3A%2F%2Fitem.rakuten.co.jp%2Fshop%2Famiibo%2F&m=x"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = pathlib.Path(tmp.name) / "listing_rejects.json"
        self.path.write_text(json.dumps({"rejected": [
            {"asin": self.ASIN, "url": "item.rakuten.co.jp/shop/amiibo"}, {"asin": "B0X"}, "x"]}),
            encoding="utf-8")
        patcher = mock.patch.object(market_prices, "LISTING_REJECTS_PATH", self.path)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _matched(self, **over):
        return {"matched_asin": self.ASIN, "title": "amiibo しずえ", "price": 2480,
                "search_keyword": "BRIO 陸橋", "_match_method": "jan_ichiba", "url": self.WRAPPED, **over}

    def test_rejected_pair_only(self):
        f = market_prices.matched_passes_quality
        self.assertFalse(f(self._matched(), 1873, amazon_title="BRIO 陸橋"))
        self.assertTrue(f(self._matched(url=self.PAGE + "2/"), 1873, amazon_title="BRIO 陸橋"))
        self.assertTrue(f(self._matched(matched_asin="B0TESTREJ2"), 1873, amazon_title="BRIO 陸橋"))
        self.assertEqual(market_prices.resolve_price(2480, self._matched(), 1873, "BRIO 陸橋"), 0)

    def test_copied_link_becomes_search(self):
        data = {"product": {"asin": self.ASIN, "name": "BRIO 陸橋", "prices": {
            "amazon": {"price": 1873, "url": "https://www.amazon.co.jp/dp/B0TESTREJ1/"},
            "rakuten": {"price": 2480, "url": self.PAGE}}}}
        build_post._attach_market_prices(data, {self.ASIN: self._matched()}, {})
        entry = data["product"]["prices"]["rakuten"]
        self.assertTrue(entry["is_search"])
        self.assertNotIn("amiibo", entry["url"])

    def test_copied_link_is_dropped_without_the_match(self):
        # 照合が別の出品に替わった・無くなったあとも、記事に写されたリンクと最安値を残さない
        for index in ({}, {self.ASIN: self._matched(url=self.PAGE + "2/", price=99999)}):
            data = {"product": {"asin": self.ASIN, "name": "BRIO 陸橋", "best_price": 1500,
                                "best_platform": "楽天市場", "prices": {
                "amazon": {"price": 1873, "url": "https://www.amazon.co.jp/dp/B0TESTREJ1/"},
                "rakuten": {"price": 1500, "url": self.WRAPPED}}}}
            build_post._attach_market_prices(data, index, {})
            self.assertTrue(data["product"]["prices"]["rakuten"]["is_search"])
            self.assertEqual(data["product"]["best_price"], 1873)

    def test_other_readers(self):
        self.assertTrue(market_prices.is_other_product_link(self.WRAPPED, self.ASIN))
        self.assertFalse(market_prices.is_other_product_link(self.PAGE + "2/", self.ASIN))
        self.assertFalse(fetch_cross_search._has_live_match({self.ASIN: self._matched()}, self.ASIN))
        self.assertIsNone(refresh_shop_prices.method_for("rakuten", self._matched(itemCode="shop:1")))
        rec = mock.Mock(asin=self.ASIN, price_amazon=1873, name_full="BRIO 陸橋",
                        price_rakuten=2480, price_yahoo=0)
        raw = {"product": {"prices": {"rakuten": {"url": self.WRAPPED}}}}
        self.assertEqual(xmas_page.shop_urls(rec, raw, {}), {})

    def test_missing_or_broken_file_is_empty(self):
        self.assertEqual(market_prices.load_listing_rejects(self.path.parent / "none.json"), frozenset())
        broken = self.path.parent / "broken.json"
        broken.write_text("[", encoding="utf-8")
        self.assertEqual(market_prices.load_listing_rejects(broken), frozenset())
        for i, rows in enumerate((123, [{"asin": "B0X", "url": 1}], None)):
            odd = self.path.parent / f"odd{i}.json"
            odd.write_text(json.dumps({"rejected": rows}), encoding="utf-8")
            self.assertEqual(market_prices.load_listing_rejects(odd), frozenset())

    def test_shipped_list_is_well_formed(self):
        path = pathlib.Path(market_prices.__file__).resolve().parent.parent / "data" / "listing_rejects.json"
        rows = json.loads(path.read_text(encoding="utf-8"))["rejected"]
        for row in rows:
            self.assertRegex(row["asin"], r"^[A-Z0-9]{10}$")
            self.assertEqual(market_prices._listing_url(row["url"]), row["url"], row["asin"])
        self.assertEqual(len(market_prices.load_listing_rejects(path)), len(rows))


class JanMatchSkipsTitleChecksTest(unittest.TestCase):
    """JAN で引いた照合には型番・題名の語の判定をかけない (#12305)。"""

    def _m(self, method, **kw):
        m = {"title": "ピープル まじまじ 気になるものを観察したい! マジミルミラー", "price": 1320,
             "url": "https://item.rakuten.co.jp/shop/1/",
             "search_keyword": "ピープル まじまじ BC-011", "_match_method": method,
             "matched_asin": "B0GR3L6Q4N"}
        m.update(kw)
        return m

    def test_jan_passes_without_model_number_in_title(self):
        self.assertTrue(market_prices.matched_passes_quality(self._m("jan_ichiba"), 1132))
        self.assertTrue(market_prices.matched_passes_quality(self._m("jan_books"), 1132))
        self.assertTrue(market_prices.matched_passes_quality(self._m("jan"), 1132))

    def test_text_match_still_needs_model_number(self):
        self.assertFalse(market_prices.matched_passes_quality(self._m("text"), 1132))
        self.assertFalse(market_prices.matched_passes_quality(self._m(None), 1132))

    def test_jan_still_checks_price_band(self):
        self.assertFalse(market_prices.matched_passes_quality(self._m("jan_ichiba", price=9000), 1132))

    def test_jan_without_amazon_price_keeps_title_checks(self):
        # Amazon の価格が無いと価格帯で裏付けられないので、型番の判定をかける
        self.assertFalse(market_prices.matched_passes_quality(self._m("jan_ichiba"), 0))

    def test_jan_with_bundle_words_only_in_shop_title_keeps_title_checks(self):
        for words in ("（5セット）", "10個セット", "専用ケース", "互換ブロック", "交換用パーツ"):
            m = self._m("jan_ichiba", title="ピープル まじまじ マジミルミラー " + words)
            self.assertFalse(market_prices.matched_passes_quality(m, 1132), words)

    def test_set_sale_only_in_shop_title_is_rejected(self):
        # 題名の語がほとんど同じでも、2 個セットや AC アダプター付きは本体の価格ではない (navi-brain#309)
        base = "ピープル まじまじ BC-011"
        for words in ("(2台セット)", "2種セット", "【2種類セット】", "セット×2", "【お得なACセット】",
                      "純正ACアダプター", "+ バンダイ AC アダプター", "水彩ペン付セット"):
            m = self._m("jan", title=f"{base} {words}")
            self.assertFalse(market_prices.matched_passes_quality(m, 1132, amazon_title=base), words)

    def test_set_sale_words_that_are_not_a_set_sale(self):
        for amazon, shop in (
            ("水鉄砲 2本セット", "水鉄砲 2個セット"),
            ("積み木クッション 16個セット", "積み木クッション １６個セット"),
            ("エッグパズル", "エッグパズル 12点セット"),
            ("絶壁スライダー", "絶壁スライダー（ボードゲームまとめ買いで15％オフクーポン対象）"),
            ("知育パッド", "知育パッド ※ACアダプターは別売"),
            ("知育パッド ACアダプター付", "知育パッド ACアダプターセット"),
            ("水鉄砲 2 本セット", "水鉄砲 2 個セット"),
            ("ベイブレードX BX-00", "ベイブレードX 4個セット"),
            ("知育パッド", "知育パッド ※専用ACアダプターは別売"),
            ("知育パッド", "知育パッド 純正ACアダプタ対応"),
            ("知育パッド", "知育パッド 純正ACアダプター（別売）"),
            ("", "ミニカー 2台セット"),
        ):
            self.assertFalse(market_prices.set_sale_conflict(amazon, shop), shop)

    def test_set_sale_count_is_not_matched_inside_a_larger_number(self):
        self.assertTrue(market_prices.set_sale_conflict("積み木 12個セット", "積み木 2個セット"))

    def test_set_sale_price_copied_into_article_is_dropped(self):
        # 記事に写した価格も同じ出品のものなので使わない
        m = self._m("jan", title="ピープル まじまじ BC-011 (2台セット)", url="https://item.rakuten.co.jp/s/1/")
        self.assertEqual(0, market_prices.resolve_price(
            1500, m, 1132, "ピープル まじまじ BC-011", existing_url=m["url"]))

    def test_bundle_words_in_both_titles_do_not_conflict(self):
        self.assertFalse(market_prices.bundle_or_accessory_conflict(
            "ボーネルンド マグ・フォーマー 追加パーツ", "マグフォーマー 追加パーツ 五角形"))
        self.assertTrue(market_prices.bundle_or_accessory_conflict(
            "スクイーズ 30個セット", "スクイーズ玩具 １０個セット"))
        # 「2個セット」は「12個セット」の一部ではない
        self.assertTrue(market_prices.bundle_or_accessory_conflict("ブロック 12個セット", "ブロック 2個セット"))

    def test_piece_counts_do_not_cut_long_numbers(self):
        self.assertEqual({10000}, market_prices.piece_counts("パズル 10000ピース"))

    def test_jan_still_checks_other_asin_url_and_used(self):
        other = self._m("jan_ichiba", url="https://www.amazon.co.jp/dp/B000000000")
        self.assertFalse(market_prices.matched_passes_quality(other, 1132))
        used = self._m("jan_ichiba", title="【中古】ピープル まじまじ マジミルミラー")
        self.assertFalse(market_prices.matched_passes_quality(used, 1132))
        gone = self._m("jan_ichiba", _gone_at="2026-12-10T00:00:00+00:00")
        self.assertFalse(market_prices.matched_passes_quality(gone, 1132))


if __name__ == "__main__":
    unittest.main()
