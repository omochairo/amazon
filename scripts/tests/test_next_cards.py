"""価格の欄のすぐ後の「ほかの候補も見てみる」(商品カード 2 枚＋案内カード 1 枚＋小さなボタン)。

固定すること:
  - 品切れのページは在庫のある近い商品、点の低いページは代わりの候補を先に使い、残りを意味の近傍で埋める
  - 出すのは今 Amazon で買える記事だけ。年齢の合わない物・種類の違う物・自分は出さない。
    対象年齢が分からない物は後回しで、3 歳未満のページには出さない
  - 一言は、このページでいま買えるいちばん安い値段と比べた事実だけ
  - テンプレートは価格の節の後に 1 回だけ出し、カードに data-nav-slot を付ける (サイト内の移動の計測)
"""
from __future__ import annotations

import pathlib
import re
import sys
import unittest

THIS_DIR = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(THIS_DIR.parent))
sys.path.insert(0, str(THIS_DIR))

import build_post as bp  # noqa: E402
from test_related_recommend import _entry  # noqa: E402

SELF = "B00SELF0000"


def _data(age="3歳〜", price=5000, **extra):
    d = {"product": {"asin": SELF, "name": "自分", "target_age": age, "prices": {}},
         "tags": ["パズル"], "competitive_analysis": [],
         "buy_offer": {"primary": {"site": "rakuten", "price": price, "kind": "cheapest"} if price else None}}
    d.update(extra)
    return d


def _cards(data, entries, near=None, buyable=None, self_score=None, self_types=("puzzle",)):
    idx = {SELF: _entry(SELF, price=0, types=self_types)}
    idx.update({e["slug"].rsplit("-", 1)[-1]: e for e in entries})
    asins = [a for a in idx if a != SELF]
    near = {a: 0.9 - i / 100 for i, a in enumerate(asins)} if near is None else near
    buyable = {a: 3000 for a in asins} if buyable is None else buyable
    bp._build_next_cards(data, idx, "/base", buyable, {SELF: near}, self_score=self_score)
    return data["next_products"]


class PickTest(unittest.TestCase):
    def test_two_nearest_buyable(self):
        cards = _cards(_data(), [_entry("B00CAND0001"), _entry("B00CAND0002"), _entry("B00CAND0003")],
                       buyable={"B00CAND0002": 3000, "B00CAND0003": 3000, SELF: 1})
        self.assertEqual([c["asin"] for c in cards], ["B00CAND0002", "B00CAND0003"])
        self.assertEqual(cards[0]["url"], "/base/products/b00cand0002/")

    def test_out_of_stock_and_low_score_picks_come_first(self):
        entries = [_entry(f"B00CAND000{i}") for i in range(1, 5)]
        self.assertEqual([c["asin"] for c in _cards(_data(oos_alternatives=[{"asin": "B00CAND0004"}]), entries)],
                         ["B00CAND0004", "B00CAND0001"])
        self.assertEqual([c["asin"] for c in _cards(_data(alternatives=[{"asin": "B00CAND0003"}]), entries)],
                         ["B00CAND0003", "B00CAND0001"])

    def test_wrong_age_or_type_is_left_out(self):
        entries = [_entry("B00OLDER001", age=144), _entry("B00OTHERTY1", types=("music",)), _entry("B00OK000001")]
        self.assertEqual([c["asin"] for c in _cards(_data(), entries)], ["B00OK000001"])

    def test_unknown_age_is_last_and_never_for_under_three(self):
        entries = [_entry("B00NOAGE001", age=None), _entry("B00OK000001"), _entry("B00ADULT001", age=216)]
        self.assertEqual([c["asin"] for c in _cards(_data(), entries)], ["B00OK000001", "B00NOAGE001"])
        baby = [_entry("B00NOAGE001", age=None), _entry("B00OK000001", age=12)]
        self.assertEqual([c["asin"] for c in _cards(_data(age="1歳〜"), baby)], ["B00OK000001"])
        # 自分の年齢が分からないページにも候補は出る。大人向けは除く
        self.assertEqual([c["asin"] for c in _cards(_data(age=""), entries)], ["B00NOAGE001", "B00OK000001"])

    def test_no_data_means_no_cards(self):
        for kw in ({"near": {}}, {"buyable": {}}):
            with self.subTest(kw=kw):
                self.assertEqual(_cards(_data(), [_entry("B00OK000001")], **kw), [])


class ReasonTest(unittest.TestCase):
    def _why(self, price, *, self_price=5000, self_score=70, score=70, types=("puzzle",)):
        entry = _entry("B00OK000001", types=types)
        entry["ivs_score_100"] = score
        return _cards(_data(price=self_price), [entry], buyable={"B00OK000001": price},
                      self_score=self_score)[0]["why"]

    def test_reason_is_a_fact(self):
        self.assertEqual(self._why(3438), "1,562円安い")
        self.assertEqual(self._why(4900), "ほぼ同じ値段")
        self.assertEqual(self._why(5200), "ほぼ同じ値段")
        self.assertEqual(self._why(9000, score=88), "スコアが18点高い")
        self.assertEqual(self._why(9000), "同じパズル")       # 高いだけの差額は書かない
        self.assertEqual(self._why(9000, types=()), "近い商品")
        self.assertEqual(self._why(9000, score=88, self_score=None), "同じパズル")  # 点を付けない品

    def test_nothing_to_buy_on_this_page(self):
        def why(amazon, **offer):
            data = _data(price=0, buy_offer={"primary": None, **offer})
            data["product"]["prices"]["amazon"] = amazon
            return _cards(data, [_entry("B00OK000001")])[0]["why"]
        self.assertEqual(why({"price": 0, "availability": "現在在庫切れです。"}), "いま在庫あり")
        self.assertEqual(why({"price": 0, "discontinued": True}, unavailable=True), "いま在庫あり")
        # 値段が分からないだけのページを、売り切れのように見せない
        self.assertEqual(why({"price": 0, "availability": "在庫あり。"}), "同じパズル")
        self.assertEqual(why({}), "同じパズル")

    def test_every_type_has_a_short_name(self):
        import toy_type
        import yaml
        raw = yaml.safe_load((THIS_DIR.parents[1] / "data" / "toy_types.yaml").read_text(encoding="utf-8"))
        keys = {t["key"] for t in (raw["types"] if isinstance(raw, dict) else raw)}
        self.assertTrue(toy_type and keys)
        self.assertLessEqual(set(bp._NEXT_TYPE_WORDS), keys)


class HubTest(unittest.TestCase):
    STEPS = [{"label": "3歳", "url": "/toys-age-3/", "key": "age-3"},
             {"label": "算数", "url": "/math-toys/", "key": "math"},
             {"label": "アンパンマン", "url": "/anpanman-toys/", "key": "ip-anpanman"},
             {"label": "診断", "url": "/diagnosis/"}]

    def _hub(self, steps):
        d = _data(next_steps=steps)
        _cards(d, [])
        return d["next_hub"], d["next_chips"]

    def test_character_then_theme_then_age(self):
        hub, chips = self._hub(self.STEPS)
        self.assertEqual(hub["key"], "ip-anpanman")
        self.assertEqual([c["label"] for c in chips], ["3歳", "算数", "診断"])
        self.assertEqual(self._hub(self.STEPS[:2])[0]["key"], "math")
        self.assertEqual(self._hub(self.STEPS[:1])[0]["key"], "age-3")
        self.assertEqual(self._hub(self.STEPS[3:]), (None, self.STEPS[3:]))


class TemplateTest(unittest.TestCase):
    CARD = {"asin": "B00CAND0001", "name": "近い<商品>1", "image": "https://example.com/a.jpg",
            "url": "/products/b00cand0001/", "score": 80, "price": 4980, "age": "3歳〜", "why": "ほぼ同じ値段"}
    HUB = {"key": "age-3", "label": "3歳の知育玩具ランキング", "url": "/toys-age-3/"}

    def _md(self, **extra):
        from test_build_post_buy_offer import AMZ, _data as data, _prices, _render
        return _render(data(_prices(AMZ), **extra))

    def test_right_after_price_section(self):
        md = self._md(next_products=[self.CARD, dict(self.CARD, score=None, age="", image="")], next_hub=self.HUB,
                      next_chips=[{"label": "おもちゃ診断（約1分）", "url": "/diagnosis/"}])
        self.assertEqual(md.count("ほかの候補も見てみる"), 1)
        self.assertRegex(md, r"\n\n## 🔎 ほかの候補も見てみる\n\n")  # 前の HTML ブロックに飲まれない
        self.assertLess(md.index('id="price-compare"'), md.index("🔎 ほかの候補"))
        self.assertLess(md.index("🔎 ほかの候補"), md.index("💡 まとめ"))
        self.assertEqual(md.count('data-nav-slot="next:product"'), 2)
        self.assertEqual(md.count('data-nav-slot="next:chip"'), 1)
        self.assertIn("近い&lt;商品&gt;1", md)
        self.assertIn('{{< next_hub key="age-3" url="/toys-age-3/" label="3歳の知育玩具ランキング" >}}', md)
        cards = re.search(r'<div class="next-cards">.*?</div>', md).group(0)
        self.assertNotIn("None", cards)
        self.assertEqual(cards.count("🏆"), 1)

    def test_nothing_to_show(self):
        self.assertNotIn("ほかの候補も見てみる", self._md(next_products=[], next_hub=None))


if __name__ == "__main__":
    unittest.main()
