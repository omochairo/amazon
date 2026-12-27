"""同じシリーズの型違いの判定と早見表 (navi-brain#211 L3)。

対象: scripts/series_siblings.py と build_post の _recommend_series_siblings・post.md.j2 の表。
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import build_post as bp  # noqa: E402
import series_siblings as ss  # noqa: E402


def _cands(*rows):
    return [(a, n, b) for a, n, b in rows]


class FindSiblingsTests(unittest.TestCase):
    def test_same_brand_similar_name_is_sibling(self):
        got = ss.find_siblings("B0000000R1", "Apitor Robot R", "apitor",
                               _cands(("B0000000J1", "Apitor Robot J", "apitor")))
        self.assertEqual([a for _, a in got], ["B0000000J1"])

    def test_other_brand_is_not_sibling(self):
        got = ss.find_siblings("B0000000R1", "Apitor Robot R", "apitor",
                               _cands(("B0000000J1", "Apitor Robot J", "other")))
        self.assertEqual(got, [])

    def test_no_brand_gives_nothing(self):
        got = ss.find_siblings("B0000000R1", "Apitor Robot R", None,
                               _cands(("B0000000J1", "Apitor Robot J", None)))
        self.assertEqual(got, [])

    def test_identical_name_is_excluded(self):
        # 色違い・まとめ買いの出品は名前が同じになる。選び分けの材料にならないので外す
        got = ss.find_siblings("B0000000R1", "Apitor Robot R", "apitor",
                               _cands(("B0000000R2", "Apitor  Robot R", "apitor")))
        self.assertEqual(got, [])

    def test_dissimilar_name_is_excluded(self):
        got = ss.find_siblings("B0000000R1", "はじめてのジグソーパズル ディズニー", "epoch",
                               _cands(("B0000000X1", "ドラえもん すごろく", "epoch")))
        self.assertEqual(got, [])

    def test_self_is_excluded_and_order_and_limit(self):
        cands = _cands(
            ("B0000000R1", "Apitor Robot R", "apitor"),
            ("B0000000J1", "Apitor Robot J", "apitor"),
            ("B0000000S1", "Apitor Robot S", "apitor"),
            ("B0000000E1", "Apitor Robot E", "apitor"),
            ("B0000000B1", "Apitor Robot B", "apitor"),
            ("B0000000X1", "Apitor Robot X Pro", "apitor"),
        )
        got = ss.find_siblings("B0000000R1", "Apitor Robot R", "apitor", cands, limit=4)
        asins = [a for _, a in got]
        self.assertNotIn("B0000000R1", asins)
        self.assertEqual(len(asins), 4)
        # 同点は ASIN 順 (決定的)
        self.assertEqual(asins, ["B0000000B1", "B0000000E1", "B0000000J1", "B0000000S1"])


class ExclusionTests(unittest.TestCase):
    def test_different_characters_are_excluded(self):
        chars = {"ドラえもん": "ドラえもん", "ウルトラマン": "ウルトラマン"}

        def character_of(n):
            return next((v for k, v in chars.items() if k in n), None)

        cands = _cands(("B0000000U1", "ころがスイッチ ウルトラマン デラックスキット", "epoch"),
                       ("B0000000P1", "ころがスイッチ ドラえもん デラックスキット2", "epoch"))
        got = ss.find_siblings("B0000000D1", "ころがスイッチ ドラえもん デラックスキット", "epoch",
                               cands, character_of=character_of)
        # 違うキャラクター同士は外し、キャラクター無しの型は残す
        self.assertEqual([a for _, a in got], ["B0000000P1"])

    def test_brand_words_are_stripped_before_comparing(self):
        self.assertEqual(ss.normalize_name("レゴ(LEGO) シティ ポリスカー", ["レゴ", "LEGO"]), "シティポリスカー")
        # 名前がブランド名だけなら消さない (空になって何とでも比べられなくなる)
        self.assertEqual(ss.normalize_name("LEGO", ["LEGO"]), "lego")

    def test_same_name_but_brand_notation_is_excluded(self):
        # 「Hape」と「Hape(ハペ)」だけ違う名前は同じ商品の別出品か色違い。型違いではない
        got = ss.find_siblings("B0000000H1", "Hape ビーズレインドロップス", "hape",
                               _cands(("B0000000H2", "Hape(ハペ) ビーズレインドロップス", "hape")),
                               brand_words=["ハペ"])
        self.assertEqual(got, [])

    def test_name_contained_in_own_name_is_excluded(self):
        # 自分の名前に丸ごと含まれる名前 (色名・型番が無い出品) は選び分けの手がかりが無い
        got = ss.find_siblings("B0000000P1", "Apitor Robot R Plus", "apitor",
                               _cands(("B0000000T1", "Apitor Robot R", "apitor"),
                                      ("B0000000B1", "Apitor Robot J Plus", "apitor")))
        self.assertEqual([a for _, a in got], ["B0000000B1"])

    def test_same_named_candidates_are_listed_once(self):
        got = ss.find_siblings("B0000000R1", "Apitor Robot R", "apitor",
                               _cands(("B0000000J1", "Apitor Robot J", "apitor"),
                                      ("B0000000J2", "Apitor Robot J", "apitor")))
        self.assertEqual([a for _, a in got], ["B0000000J1"])

    def test_long_vowel_mark_is_kept(self):
        self.assertIn("ー", ss.normalize_name("スーパーブロック"))


class MentionTests(unittest.TestCase):
    def test_single_letter_model_is_matched_with_previous_word(self):
        self.assertEqual(ss.distinct_tokens("Apitor Robot R", "Apitor Robot J"), ["robot j"])
        self.assertTrue(ss.mentions_sibling("プログラミングを先に学ぶなら RobotJ が向く",
                                            "Apitor Robot R", "Apitor Robot J"))
        self.assertFalse(ss.mentions_sibling("J リーグ好きにも", "Apitor Robot R", "Apitor Robot J"))

    def test_short_and_generic_words_are_joined_with_neighbors(self):
        self.assertEqual(ss.distinct_tokens("ビーズコースター", "ビーズコースター ミニ"), ["ビーズコースター ミニ"])
        self.assertFalse(ss.mentions_sibling("ミニカーで遊ぶ", "ビーズコースター", "ビーズコースター ミニ"))
        self.assertEqual(ss.distinct_tokens("ブロック L", "S ブロック"), ["s ブロック"])
        self.assertFalse(ss.mentions_sibling("3歳以上が対象", "パズル 2歳", "パズル 3歳"))

    def test_shared_long_vowel_word_is_not_distinct(self):
        self.assertEqual(ss.distinct_tokens("スーパーブロック S", "スーパーブロック L"), ["スーパーブロック l"])
        self.assertFalse(ss.mentions_sibling("スーパーブロックは大きい", "スーパーブロック S", "スーパーブロック L"))

    def test_mentions_distinct_word(self):
        self.assertTrue(ss.mentions_sibling("Lサイズは大きく倒しやすい", "いろいろドミノ Sサイズ",
                                            "いろいろドミノ Lサイズ"))

    def test_shared_words_do_not_count(self):
        self.assertFalse(ss.mentions_sibling("いろいろドミノは木製です", "いろいろドミノ Sサイズ",
                                             "いろいろドミノ Lサイズ"))

    def test_empty_text(self):
        self.assertFalse(ss.mentions_sibling("", "A B", "A C"))


def _entry(asin, name, *, brand="apitor", price=5000, age=72, score=80):
    return {"slug": f"2026-01-01-{asin}", "name": name, "brand": brand, "series": [],
            "amazon_price": price, "age_min_months": age, "ivs_score_100": score,
            "toy_types": ["programming"], "image": ""}


def _data(asin, name, brand="Apitor", price=None):
    product = {"asin": asin, "name": name, "brand": brand}
    if price is not None:
        product["prices"] = {"amazon": {"price": price}}
    return {"product": product, "tags": []}


class RecommendSeriesSiblingsTests(unittest.TestCase):
    def test_rows_start_with_self_and_carry_build_time_values(self):
        idx = {
            "B0000000R1": _entry("B0000000R1", "Apitor Robot R", price=6675, age=72, score=76),
            "B0000000J1": _entry("B0000000J1", "Apitor Robot J", price=8760, age=84, score=78),
            "B0000000Z1": _entry("B0000000Z1", "まったく別の商品", price=1000),
        }
        data = _data("B0000000R1", "Apitor Robot R")
        bp._recommend_series_siblings(data, idx, "")
        rows = data["series_siblings"]
        self.assertEqual([r["asin"] for r in rows], ["B0000000R1", "B0000000J1"])
        self.assertTrue(rows[0]["is_self"])
        self.assertFalse(rows[1]["is_self"])
        self.assertEqual(rows[1]["internal_url"], "/products/b0000000j1/")
        self.assertEqual(rows[1]["price"], 8760)
        self.assertEqual(rows[1]["age_label"], "7歳以上")
        self.assertEqual(rows[1]["score"], 78)

    def test_self_row_uses_page_values(self):
        # 自記事の行は、このページに出す名前・価格・点数 (索引の値ではない)
        idx = {
            "B0000000R1": _entry("B0000000R1", "Apitor Robot R", price=6675, score=76),
            "B0000000J1": _entry("B0000000J1", "Apitor Robot J"),
        }
        data = _data("B0000000R1", "元の名前 Robot R", price=5980)
        bp._recommend_series_siblings(data, idx, "", self_score=79)
        row = data["series_siblings"][0]
        self.assertEqual((row["name"], row["price"], row["score"]), ("元の名前 Robot R", 5980, 79))

    def test_no_sibling_gives_empty(self):
        idx = {"B0000000R1": _entry("B0000000R1", "Apitor Robot R"),
               "B0000000Z1": _entry("B0000000Z1", "まったく別の商品")}
        data = _data("B0000000R1", "Apitor Robot R")
        bp._recommend_series_siblings(data, idx, "")
        self.assertEqual(data["series_siblings"], [])

    def test_self_not_in_index_gives_empty(self):
        idx = {"B0000000J1": _entry("B0000000J1", "Apitor Robot J")}
        data = _data("B0000000R1", "Apitor Robot R")
        bp._recommend_series_siblings(data, idx, "")
        self.assertEqual(data["series_siblings"], [])

    def test_unknown_price_age_score_render_as_dash(self):
        idx = {
            "B0000000R1": _entry("B0000000R1", "Apitor Robot R"),
            "B0000000J1": _entry("B0000000J1", "Apitor Robot J", price=0, age=None, score=None),
        }
        data = _data("B0000000R1", "Apitor Robot R")
        bp._recommend_series_siblings(data, idx, "")
        row = data["series_siblings"][1]
        self.assertEqual((row["price"], row["age_label"], row["score"]), (0, "", None))


class TemplateTests(unittest.TestCase):
    def _render(self, **ctx):
        import jinja2
        env = jinja2.Environment(loader=jinja2.FileSystemLoader(os.path.join(os.path.dirname(HERE), "templates")))
        src = env.loader.get_source(env, "post.md.j2")[0]
        start = src.index("{% macro series_table")
        end = src.index("{% if same_price_band and same_price_band.cards %}")
        snippet = "{% macro narrative_section(v) %}{{ v }}{% endmacro %}{% macro buy_box(x) %}{% endmacro %}" + src[start:end]
        return env.from_string(snippet).render(**ctx)

    ROWS = [
        {"asin": "B0000000R1", "name": "Robot R", "internal_url": "/products/b0000000r1/",
         "age_label": "6歳以上", "price": 6675, "score": 76, "is_self": True},
        {"asin": "B0000000J1", "name": "Robot J", "internal_url": "/products/b0000000j1/",
         "age_label": "", "price": 0, "score": None, "is_self": False},
    ]

    def test_table_inside_how_to_choose(self):
        out = self._render(narrative={"how_to_choose": "選び分けの文"}, product={"name": "Robot R"},
                           series_siblings=self.ROWS, competitive_analysis=[1])
        self.assertIn("選び方：似た商品とどう選び分ける？", out)
        self.assertIn("series-siblings-table", out)
        self.assertLess(out.index("series-siblings-table"), out.index("選び分けの文"))
        self.assertIn("<strong>Robot R</strong>（この商品）", out)
        self.assertIn('<a href="/products/b0000000j1/" data-nav-slot="product:series">Robot J</a>', out)
        self.assertIn("￥6,675", out)
        self.assertIn("<td>—</td>", out)

    def test_names_are_escaped(self):
        rows = [dict(self.ROWS[0], name="A&B <x>"), self.ROWS[1]]
        out = self._render(narrative={}, product={"name": "A"}, series_siblings=rows)
        self.assertIn("A&amp;B &lt;x&gt;", out)

    def test_table_alone_without_how_to_choose(self):
        out = self._render(narrative={}, product={"name": "Robot R"}, series_siblings=self.ROWS)
        self.assertIn("🧭 同じシリーズの型違い", out)
        self.assertIn("series-siblings-table", out)

    def test_nothing_without_siblings(self):
        out = self._render(narrative={}, product={"name": "Robot R"}, series_siblings=[])
        self.assertNotIn("series-siblings", out)


if __name__ == "__main__":
    unittest.main()
