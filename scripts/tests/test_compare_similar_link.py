"""🆚 の似た商品をまとめて /compare/ で開くリンク (#2688)。

対象: build_post._attach_compare_url と post.md.j2 のリンク行。
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import build_post as bp  # noqa: E402


def _c(asin, internal=True):
    c = {"asin": asin, "name": asin}
    if internal:
        c["internal_url"] = f"/products/{asin.lower()}/"
    return c


class AttachCompareUrlTests(unittest.TestCase):
    def _run(self, ca, self_asin="B0SELF0001", base=""):
        data = {"product": {"asin": self_asin}, "competitive_analysis": ca}
        bp._attach_compare_url(data, base)
        return data

    def test_self_first_then_internal_competitors(self):
        d = self._run([_c("B0AAAAAAA1"), _c("B0BBBBBBB2")])
        self.assertEqual(d["compare_url"], "/compare/?asins=B0SELF0001,B0AAAAAAA1,B0BBBBBBB2")
        self.assertEqual(d["compare_count"], 2)

    def test_competitors_without_article_are_skipped(self):
        d = self._run([_c("B0AAAAAAA1", internal=False), _c("B0BBBBBBB2")])
        self.assertEqual(d["compare_url"], "/compare/?asins=B0SELF0001,B0BBBBBBB2")
        self.assertEqual(d["compare_count"], 1)

    def test_no_link_when_nothing_to_compare(self):
        d = self._run([_c("B0AAAAAAA1", internal=False)])
        self.assertNotIn("compare_url", d)
        self.assertNotIn("compare_count", d)

    def test_capped_at_compare_max(self):
        ca = [_c(f"B0AAAAAAA{i}") for i in range(1, 7)]
        d = self._run(ca)
        asins = d["compare_url"].split("=", 1)[1].split(",")
        self.assertEqual(len(asins), bp._COMPARE_LINK_MAX)
        self.assertEqual(asins[0], "B0SELF0001")

    def test_dedup_and_self_excluded(self):
        d = self._run([_c("B0SELF0001"), _c("b0aaaaaaa1"), _c("B0AAAAAAA1")])
        self.assertEqual(d["compare_url"], "/compare/?asins=B0SELF0001,B0AAAAAAA1")

    def test_invalid_asin_skipped(self):
        d = self._run([_c("not-an-asin"), _c("B0AAAAAAA1")])
        self.assertEqual(d["compare_url"], "/compare/?asins=B0SELF0001,B0AAAAAAA1")

    def test_site_base_path_prefixed(self):
        d = self._run([_c("B0AAAAAAA1")], base="/navi")
        self.assertTrue(d["compare_url"].startswith("/navi/compare/?asins="))

    def test_missing_product_or_list_is_noop(self):
        data = {"competitive_analysis": [_c("B0AAAAAAA1")]}
        bp._attach_compare_url(data, "")
        self.assertNotIn("compare_url", data)
        data = {"product": {"asin": "B0SELF0001"}}
        bp._attach_compare_url(data, "")
        self.assertNotIn("compare_url", data)

    def test_stale_value_cleared(self):
        data = {"product": {"asin": "B0SELF0001"}, "competitive_analysis": [],
                "compare_url": "/compare/?asins=OLD", "compare_count": 3}
        bp._attach_compare_url(data, "")
        self.assertNotIn("compare_url", data)
        self.assertNotIn("compare_count", data)


class TemplateTests(unittest.TestCase):
    def test_link_is_nofollow_and_measured(self):
        path = os.path.join(os.path.dirname(HERE), "templates", "post.md.j2")
        with open(path, encoding="utf-8") as f:
            src = f.read()
        i = src.index("compare-similar-link")
        line = src[src.rfind("\n", 0, i) + 1: src.find("\n", i)]
        self.assertIn('rel="nofollow"', line)
        self.assertIn('data-nav-slot="product:compare-similar"', line)
        self.assertIn("{{ compare_url }}", line)


if __name__ == "__main__":
    unittest.main()
