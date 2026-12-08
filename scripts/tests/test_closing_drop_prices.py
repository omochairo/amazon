"""navi-brain#241: 締め (narrative.closing) から生成時の金額・価格の言い切りを文ごと落とす。

固定すること:
  - 冒頭と同じ基準 (金額・「価格は」で始まる・「最安」「最も手頃」・「執筆時点」) の文を落とす
  - 句は削らず文ごと落とす (指す先の無い「そちらで…」を残さない)
  - 当たらない文・商品の話・「在庫を見つけたら」などはそのまま
  - 全部落ちたら固定文を 1 つ置き、節を空にしない
  - 文字列の closing・配列以外の値にも壊れない
  - 二度かけても変わらない
"""
from __future__ import annotations

import pathlib
import sys
import unittest

THIS_DIR = pathlib.Path(__file__).resolve().parent
SCRIPTS_DIR = THIS_DIR.parent
sys.path.insert(0, str(SCRIPTS_DIR))

import build_post as bp  # noqa: E402

KEEP1 = "総合的に、お世話好きなお子さまへのプレゼントで迷う保護者の方には自信を持って推せる一品です。"
KEEP2 = "人気カラーは品薄になることもあるため、Amazon等で在庫を見つけたら早めの確保をおすすめします。"


class DropClosingPricesTest(unittest.TestCase):
    def drop(self, c):
        return bp._drop_closing_price_sentences(c)

    def test_drops_sentence_with_yen_amount(self):
        price = "価格はAmazonが定価の6380円で実質的な最安値圏となっており、購入しやすい環境が整っています。"
        self.assertEqual(self.drop([KEEP1, price, KEEP2]), [KEEP1, KEEP2])

    def test_drops_cheapest_claim_without_amount(self):
        for s in (
            "最安はAmazonで、送料無料でお得に購入できます。",
            "価格は楽天とAmazonでほぼ横並びです。",
            "本記事執筆時点でAmazonにて販売されており、入手しやすい状況です。",
            "Amazonが最も手頃で、在庫も安定しています。",
            "Amazonなら￥4,980で購入できます。",
        ):
            with self.subTest(s=s):
                self.assertEqual(self.drop([KEEP1, s]), [KEEP1])

    def test_drops_closing_only_claims(self):
        for s in (
            "現時点ではAmazonが最も安く、Amazonでの購入が最適です。",
            "Amazonであれば最もお得に入手できます。",
            "10台セットで約1万円という価格は安価ではありませんが、十分な価値があります。",
            "各サイトで基本価格は同じなので、普段のモールで選べます。",
            "「どこで買うのが一番お得に手に入るか」と購入先について悩む方もいるでしょう。",
            "「最終的にどのサイトで買うべきか」という疑問にお答えします。",
        ):
            with self.subTest(s=s):
                self.assertEqual(self.drop([KEEP1, s]), [KEEP1])

    def test_coin_and_100yen_shop_are_not_prices(self):
        for s in (
            "100円均一ショップ等でも類似品は見かけますが、セットを確実に手に入れたい方にはおすすめです。",
            "100円玉や500円玉を使ったお店屋さんごっこが楽しめます。",
        ):
            with self.subTest(s=s):
                closing = [KEEP1, s]
                self.assertIs(self.drop(closing), closing)

    def test_drops_whole_sentence_not_clause(self):
        s = "最安はAmazonですが、そちらでの購入をおすすめします。"
        self.assertEqual(self.drop([KEEP1, s]), [KEEP1])

    def test_multi_sentence_item_keeps_other_sentences(self):
        item = "最安はAmazonです。" + KEEP2
        self.assertEqual(self.drop([KEEP1, item]), [KEEP1, KEEP2])

    def test_untouched_when_no_target(self):
        closing = [KEEP1, KEEP2, "Amazonベーシックの収納箱と組み合わせても便利です。"]
        self.assertIs(self.drop(closing), closing)

    def test_all_dropped_gets_fixed_sentence(self):
        out = self.drop(["最安はAmazonです。", "価格は3,980円です。"])
        self.assertEqual(out, [bp._CLOSING_ALL_DROPPED_TEXT])

    def test_string_closing(self):
        self.assertEqual(self.drop(KEEP1 + "最安はAmazonです。"), KEEP1)
        self.assertEqual(self.drop("最安はAmazonです。"), bp._CLOSING_ALL_DROPPED_TEXT)
        self.assertEqual(self.drop(KEEP1), KEEP1)

    def test_non_text_values(self):
        self.assertIsNone(self.drop(None))
        self.assertEqual(self.drop({"a": 1}), {"a": 1})
        self.assertEqual(self.drop([{"x": 1}, "最安はAmazonです。", KEEP1]), [{"x": 1}, KEEP1])

    def test_idempotent(self):
        closing = [KEEP1, "最安はAmazonです。", KEEP2]
        once = self.drop(closing)
        self.assertEqual(self.drop(once), once)
        fixed = self.drop(["最安はAmazonです。"])
        self.assertEqual(self.drop(fixed), fixed)


class DropSectionPricesTest(unittest.TestCase):
    """gift_appeal / how_to_choose / why_this_product にも同じ基準を掛ける (固定文は置かない)。"""

    def drop(self, v):
        return bp._drop_price_sentences(v)

    def test_sections_are_listed(self):
        self.assertEqual(
            set(bp._PRICE_DROP_SECTIONS), {"gift_appeal", "how_to_choose", "why_this_product"}
        )

    def test_drops_price_sentences_keeps_others(self):
        gift = "Amazon価格638円という負担になりにくい価格帯が魅力です。"
        self.assertEqual(self.drop([KEEP1, gift]), [KEEP1])

    def test_all_dropped_becomes_empty_without_fixed_sentence(self):
        self.assertEqual(self.drop(["価格は3,980円です。", "最安はAmazonです。"]), [])
        self.assertEqual(self.drop("最安はAmazonです。"), "")

    def test_untouched_when_no_target(self):
        v = [KEEP1, KEEP2]
        self.assertIs(self.drop(v), v)

    def test_keep_positions_then_compact(self):
        v = ["最安はAmazonです。", KEEP1, "価格は3,980円です。" + KEEP2]
        kept = bp._drop_price_sentences(v, keep_positions=True)
        self.assertEqual(kept, ["", KEEP1, KEEP2])  # 段落番号は変わらない
        nar = {"how_to_choose": kept, "closing": ["", KEEP1]}
        bp._compact_empty_paragraphs(nar)
        self.assertEqual(nar["how_to_choose"], [KEEP1, KEEP2])
        self.assertEqual(nar["closing"], ["", KEEP1])  # 対象外の節は触らない

    def test_all_dropped_with_positions_compacts_to_empty(self):
        nar = {"gift_appeal": bp._drop_price_sentences(["最安はAmazonです。"], keep_positions=True)}
        bp._compact_empty_paragraphs(nar)
        self.assertEqual(nar["gift_appeal"], [])

    def test_closing_still_gets_fixed_sentence(self):
        self.assertEqual(
            bp._drop_closing_price_sentences(["最安はAmazonです。"]),
            [bp._CLOSING_ALL_DROPPED_TEXT],
        )


if __name__ == "__main__":
    unittest.main()
