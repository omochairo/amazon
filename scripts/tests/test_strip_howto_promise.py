import pathlib

import pytest

from build_post import _frontmatter_meta
from official_howto import strip_howto_promise


@pytest.mark.parametrize("before,after", [
    ("Xの口コミ・最安値・遊び方を比較", "Xの口コミ・最安値を比較"),
    ("Xの遊び方・口コミ・最安値を比較", "Xの口コミ・最安値を比較"),
    ("Xの遊び方や対象年齢を解説", "Xの対象年齢を解説"),
    ("Xの最安値と遊び方", "Xの最安値"),
    ("Xの知育効果とおすすめの遊び方！", "Xの知育効果！"),
    ("Xの口コミ・最安値は？遊び方を3サイト横断で比較", "Xの口コミ・最安値は？3サイト横断で比較"),
    # 並びでない使い方は商品名かもしれないので触らない
    ("遊び方いっぱいカラフルつみきの口コミ", "遊び方いっぱいカラフルつみきの口コミ"),
    ("Xはルールも学べる？", "Xはルールも学べる？"),
])
def test_strip_howto_promise(before, after):
    assert strip_howto_promise(before) == after


def _meta(has_official_howto):
    data = {
        "title": "テスト積み木の口コミ・最安値・遊び方を3サイト横断で徹底比較",
        "product": {"asin": "B0HOWTO00001", "name": "テスト積み木"},
    }
    return _frontmatter_meta(data, "2026-01-01-B0HOWTO00001", False, {}, pathlib.Path("x.json"),
                             has_official_howto=has_official_howto)


def test_frontmatter_title_drops_promise_only_without_official_url():
    without, with_url = _meta(False), _meta(True)
    assert "遊び方" not in without["title"]
    assert "遊び方" in with_url["title"]
    # <title> 用の seo_title は変えない
    assert without.get("seo_title") == with_url.get("seo_title")
