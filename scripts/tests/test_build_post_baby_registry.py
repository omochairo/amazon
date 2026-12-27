"""omcha-ops#19 P2 — 0 歳台の記事にだけ「らくらくベビー」の案内を出す。

Bounty (登録 1 件の固定報酬) は商品紹介料と桁が違う一方、対象年齢の合わない
記事に出すと「クリックはあるが登録に至らない」導線が増えるだけになる。
判定の境界がここのテスト対象:

  - 「0ヶ月〜」と「対象年齢の記載なし」は _parse_age_min_months が
    どちらも 0 を返す。前者だけを通し、後者は落とす
  - 1 歳以上は出さない (割引が使えるのは出産の少し後まで)
  - 割引の数字は確かめた日から期限内だけ。過ぎたら数字なしの文に戻る (景表法)
  - URL は hugo/config.toml の [params].babyRegistryUrl (未設定は既定値)
  - tag= はここでは付けない (P1 の _force_amazon_partner_tag が 1 点で付ける)
"""
from __future__ import annotations

import datetime
import pathlib
import re
import sys
import tempfile
import unittest

THIS_DIR = pathlib.Path(__file__).resolve().parent
REPO_ROOT = THIS_DIR.parent.parent  # amazon-clone/
sys.path.insert(0, str(REPO_ROOT / "scripts"))
sys.path.insert(0, str(THIS_DIR))

from build_post import (  # type: ignore[import-not-found]
    _BABY_REGISTRY_URL_DEFAULT,
    _baby_registry_offer,
    _build_baby_registry_context,
    _force_amazon_partner_tag,
    _is_baby_targeted_age,
    _load_baby_registry_url,
)


class IsBabyTargetedAgeTests(unittest.TestCase):
    def test_infant_ranges_are_eligible(self):
        for raw in ("0ヶ月〜", "0歳〜", "0歳〜2歳", "3ヶ月〜", "6ヶ月以上",
                    "10ヶ月〜"):
            with self.subTest(raw=raw):
                self.assertTrue(_is_baby_targeted_age(raw))

    def test_older_ages_are_not_eligible(self):
        for raw in ("1歳〜", "1歳以上", "1歳半〜", "1.5歳以上", "18ヶ月〜", "1歳6ヶ月〜", "2歳〜", "3歳以上", "3歳〜7歳", "6歳以上", "12歳〜"):
            with self.subTest(raw=raw):
                self.assertFalse(_is_baby_targeted_age(raw))

    def test_unknown_age_is_not_eligible(self):
        # ここが本丸: 月齢だけ見ると「対象年齢の記載なし」も 0 になり、
        # 乳児向けと同じ扱いで CTA が出てしまう。
        for raw in ("対象年齢の記載なし", "指定なし", "全年齢", "大人向け",
                    "幼児（受験期）", "", None):
            with self.subTest(raw=raw):
                self.assertFalse(_is_baby_targeted_age(raw))

    def test_boundary_is_11_months(self):
        self.assertTrue(_is_baby_targeted_age("11ヶ月〜"))
        self.assertFalse(_is_baby_targeted_age("12ヶ月〜"))


class BuildBabyRegistryContextTests(unittest.TestCase):
    def test_eligible_returns_url(self):
        ctx = _build_baby_registry_context("6ヶ月〜", _BABY_REGISTRY_URL_DEFAULT)
        self.assertEqual(ctx, {"url": _BABY_REGISTRY_URL_DEFAULT})

    def test_not_eligible_returns_none(self):
        self.assertIsNone(_build_baby_registry_context("3歳〜", _BABY_REGISTRY_URL_DEFAULT))

    def test_empty_url_disables_the_cta(self):
        self.assertIsNone(_build_baby_registry_context("6ヶ月〜", ""))

    def test_override_age_wins_over_article_text(self):
        # 記事は「0歳〜」でも、age_overrides.json でメーカーが 4 歳以上なら出さない
        self.assertIsNone(_build_baby_registry_context("0歳〜", _BABY_REGISTRY_URL_DEFAULT, 48))
        # 逆に記事の表記が読めなくても、確かめた年齢が乳児帯なら出す
        self.assertEqual(_build_baby_registry_context("", _BABY_REGISTRY_URL_DEFAULT, 6),
                         {"url": _BABY_REGISTRY_URL_DEFAULT})


class LoadBabyRegistryUrlTests(unittest.TestCase):
    def _config(self, body: str) -> pathlib.Path:
        d = pathlib.Path(tempfile.mkdtemp())
        p = d / "config.toml"
        p.write_text(body, encoding="utf-8")
        return p

    def test_reads_param(self):
        p = self._config('[params]\nbabyRegistryUrl = "https://www.amazon.co.jp/baby-reg/x"\n')
        self.assertEqual(_load_baby_registry_url(p), "https://www.amazon.co.jp/baby-reg/x")

    def test_missing_param_falls_back_to_default(self):
        p = self._config('[params]\namazonPartnerTag = "x-22"\n')
        self.assertEqual(_load_baby_registry_url(p), _BABY_REGISTRY_URL_DEFAULT)

    def test_missing_file_falls_back_to_default(self):
        self.assertEqual(
            _load_baby_registry_url(pathlib.Path("does/not/exist.toml")),
            _BABY_REGISTRY_URL_DEFAULT,
        )

    def test_malformed_toml_falls_back_to_default(self):
        p = self._config("[params\nbroken")
        self.assertEqual(_load_baby_registry_url(p), _BABY_REGISTRY_URL_DEFAULT)


TERMS = """verified_on: 2026-09-24
valid_days: 120
prime_percent: 10
member_percent: 5
max_spend_yen: 100000
after_birth_days: 90
"""


class OfferTermsTests(unittest.TestCase):
    def _offer(self, body: str = TERMS, day: str = "2026-10-01"):
        p = pathlib.Path(tempfile.mkdtemp()) / "terms.yaml"
        p.write_text(body, encoding="utf-8")
        return _baby_registry_offer(p, datetime.date.fromisoformat(day))

    def test_numbers_come_from_the_file(self):
        self.assertEqual(self._offer(), {
            "prime": 10, "member": 5, "after_birth_days": 90, "max_spend_man": 10,
            "examples": [{"spend": "5,000", "off": "500"}, {"spend": "5万", "off": "5,000"}]})
        self.assertEqual([x["off"] for x in self._offer(TERMS.replace("percent: 10", "percent: 15"))["examples"]],
                         ["750", "7,500"])

    def test_expires_by_itself(self):
        self.assertIsNotNone(self._offer(day="2027-01-22"))  # 確かめた日から 120 日目まで
        self.assertIsNone(self._offer(day="2027-01-23"))

    def test_broken_or_missing_terms_mean_no_numbers(self):
        for body in ("", "[", "- a", TERMS.replace("verified_on: 2026-09-24\n", ""),
                     TERMS.replace("2026-09-24", "そのうち"), TERMS.replace("member_percent: 5\n", ""),
                     TERMS.replace("verified_on: 2026-09-24", "verified_on: 2099-01-01"),
                     TERMS.replace("prime_percent: 10", "prime_percent: 0"),
                     TERMS.replace("prime_percent: 10", "prime_percent: 120"),
                     TERMS.replace("prime_percent: 10", "prime_percent: true"),
                     TERMS.replace("100000", "5000")):
            with self.subTest(body=body):
                self.assertIsNone(self._offer(body))
        self.assertIsNone(_baby_registry_offer(pathlib.Path("does/not/exist.yaml")))

    def test_committed_file_is_readable(self):
        import build_post
        import yaml
        path = build_post._BABY_REGISTRY_TERMS_DEFAULT
        verified = yaml.safe_load(path.read_text(encoding="utf-8")).get("verified_on")
        if verified is None:  # 確かめられないので数字を出さないと決めた状態
            self.assertIsNone(_baby_registry_offer(path))
        else:
            self.assertIsNotNone(_baby_registry_offer(path, verified))


class RenderTests(unittest.TestCase):
    def _aside(self, offer) -> tuple[str, str]:
        from test_build_post_buy_offer import AMZ, _data, _prices, _render
        md = _render(_data(_prices(AMZ), baby_registry={"url": _BABY_REGISTRY_URL_DEFAULT},
                           baby_registry_offer=offer))
        return md, re.search(r'<aside class="baby-registry-cta">.*?</aside>', md).group(0)

    def test_after_price_section_with_numbers(self):
        md, aside = self._aside({"prime": 10, "member": 5, "after_birth_days": 90, "max_spend_man": 10,
                                 "examples": [{"spend": "5,000", "off": "500"}]})
        self.assertLess(md.index('id="price-compare"'), md.index(aside))
        self.assertLess(md.index(aside), md.index("💡 まとめ"))
        for text in ("妊娠中〜生後90日の方へ", "10%OFF", "5,000円なら<b>500円引き", "ほかの方は5%",
                     "合計10万円分まで", 'data-cta-slot="baby-registry"', "sponsored"):
            self.assertIn(text, aside)
        self.assertRegex(md, r"\n\n<aside class=\"baby-registry-cta\">")  # 前の HTML ブロックに飲まれない

    def test_no_numbers_after_expiry(self):
        _md, aside = self._aside(None)
        text = re.sub(r"<[^>]+>", "", aside)
        self.assertNotRegex(text, r"\d")
        self.assertIn("割引に", text)
        self.assertNotIn("None", text)

    def test_not_rendered_for_other_ages(self):
        from test_build_post_buy_offer import AMZ, _data, _prices, _render
        self.assertNotIn("baby-registry-cta", _render(_data(_prices(AMZ), baby_registry=None)))


class RegistryUrlGetsTaggedTests(unittest.TestCase):
    """導線の URL も P1 の強制を通る (tag 無しで配信されない)。"""

    def test_tag_is_appended_by_the_single_enforcement_point(self):
        html = f'<a href="{_BABY_REGISTRY_URL_DEFAULT}" rel="sponsored">x</a>'
        out = _force_amazon_partner_tag(html, "chk01-22")
        self.assertIn("https://www.amazon.co.jp/baby-reg/?tag=chk01-22", out)


class ConfiguredUrlIsAmazonTests(unittest.TestCase):
    """config.toml の値が amazon.co.jp でなくなると tag 強制も計測も効かない。"""

    def test_committed_config_points_at_amazon(self):
        url = _load_baby_registry_url(REPO_ROOT / "hugo" / "config.toml")
        self.assertTrue(url.startswith("https://www.amazon.co.jp/"), url)


if __name__ == "__main__":
    unittest.main()
