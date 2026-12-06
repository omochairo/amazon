"""冒頭「この記事はこんな方へ」の対象年齢 (build_post._persona_age_text)。

固定すること:
  - 書き手の persona_fit.age_range の下限が、商品カードの年齢 (age_min_months) と同じならそのまま出す
  - 下限が食い違えば、age_min_months と同じ文字列 (product.target_age) を出す
    (冒頭「3歳〜6歳」・カード「6歳〜」のような食い違いがあった。2026-12-06)
  - 節句・正月の飾り物は年齢を出さない (#9186)
  - persona_fit.age_range が無ければ出さない (今までどおり)
"""
from __future__ import annotations

import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

import build_post  # noqa: E402


def _data(age_range, target_age=None, name="積み木"):
    product = {"asin": "B000PERSONA", "name": name}
    if target_age is not None:
        product["target_age"] = target_age
    return {"product": product, "persona_fit": {"age_range": age_range} if age_range else {}}


def test_same_lower_bound_keeps_writer_text():
    assert build_post._persona_age_text(_data("3歳〜6歳", "3歳以上")) == "3歳〜6歳"


def test_lower_than_card_uses_target_age():
    assert build_post._persona_age_text(_data("3歳〜6歳", "6歳以上")) == "6歳以上"


def test_higher_than_card_uses_target_age():
    assert build_post._persona_age_text(_data("3歳以上", "1.5歳以上")) == "1.5歳以上"


def test_no_target_age_keeps_writer_text():
    assert build_post._persona_age_text(_data("2歳〜")) == "2歳〜"


def test_seasonal_decoration_hides_age():
    assert build_post._persona_age_text(_data("0歳〜", "0歳〜", name="五月人形 兜飾り")) is None


def test_no_persona_age():
    assert build_post._persona_age_text(_data(None, "3歳以上")) is None
