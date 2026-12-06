"""構造化データの brand に「ノーブランド」「不明」を出さない (build_post._is_real_brand)。"""
from __future__ import annotations

import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

import build_post  # noqa: E402


def test_non_brand_words_are_not_brands():
    for raw in ("ノーブランド", "ノーブランド品", "不明", "", None, "  "):
        assert not build_post._is_real_brand(raw), raw


def test_real_brands_are_kept_as_is():
    # 表記ゆれ・メーカー名への寄せは brand の判定に関係しない (元の値のまま出す)
    for raw in ("レゴ(LEGO)", "フィッシャープライス", "BRIO", "SHIMATARO"):
        assert build_post._is_real_brand(raw), raw
