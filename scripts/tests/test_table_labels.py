"""scripts/table_labels.py のテスト (比較表の一言ラベル)。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import family_games_page as fg  # noqa: E402
import indoor_play_page as ip  # noqa: E402
import magnet_blocks_page as mb  # noqa: E402
from table_labels import PRICE, add_labels  # noqa: E402


def _rows(*prices, out=()):
    return [{"best_price": p, "xmas": {"stockout_30d": i in out}} for i, p in enumerate(prices)]


def _labels(rows, metrics=(PRICE,)):
    add_labels(rows, metrics)
    return [r.get("badges") for r in rows]


def test_labels_only_the_single_best_row():
    assert _labels(_rows(4000, 3000, 5000, 6000)) == [None, ["いちばん安い"], None, None]


@pytest.mark.parametrize("prices", [
    (3000, 3000, 5000, 6000),   # 同じ値で並ぶ
    (3000, 4000, 5000),         # 件数が足りない
    (3000, 4000, None, None),   # 分からない行が多い
    (None, None, None, None),
])
def test_no_label_when_best_is_not_clear(prices):
    assert not any(_labels(_rows(*prices)))


def test_stocked_out_winner_gets_no_label_and_second_is_not_promoted():
    """2 位に「いちばん安い」と付けると、表の数字と食い違う。"""
    assert not any(_labels(_rows(3000, 4000, 5000, 6000, out={0})))


def _magnet(price, pieces, age=36, mini=False):
    return {"best_price": price, "age_min_months": age, "xmas": {},
            "magnet": {"pieces": pieces, "mini": mini, "unit_price": round(price / pieces) if pieces else None}}


def test_magnet_labels():
    rows = [_magnet(8000, 80), _magnet(3000, 25), _magnet(9000, 180), _magnet(6000, None, age=18)]
    assert _labels(rows, mb.TABLE_LABELS) == [
        None, ["いちばん安い"], ["1ピースがいちばん安い", "ピース数がいちばん多い"], ["対象年齢がいちばん低い"]]


def test_mini_pieces_are_not_recommended_by_unit_price():
    rows = [_magnet(8000, 80), _magnet(3000, 60, mini=True), _magnet(9000, 90), _magnet(7000, 60)]
    assert _labels(rows, mb.TABLE_LABELS)[1] == ["いちばん安い"]


def test_indoor_labels():
    rows = [{"best_price": 5000 + i, "age_min_months": 24, "xmas": {}, "indoor": {"load_kg": kg}}
            for i, kg in enumerate((50, 110, None, 80))]
    assert _labels(rows, ip.TABLE_LABELS) == [["いちばん安い"], ["耐荷重がいちばん大きい"], None, None]


@pytest.mark.parametrize("top,want", [
    ({"min": 2, "max": 10}, ["いちばん大人数で遊べる"]),
    ({"min": 1, "max": None}, None),  # 「何人でも」は上限が分からない
])
def test_games_labels(top, want):
    players = [top, {"min": 2, "max": 4}, {"min": 2, "max": 6}, {"min": 2, "max": 4}]
    rows = [{"best_price": 1000, "xmas": {}, "game": {"players": p}} for p in players]
    assert _labels(rows, fg.TABLE_LABELS) == [want, None, None, None]
