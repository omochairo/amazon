"""記事の文から読む事実 (navi-brain#293)。AI は偽物を渡す。"""
from __future__ import annotations

import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import play_facts as pf  # noqa: E402


@pytest.mark.parametrize("name,features,want", [
    ("プラレール R-01 直線レール", [], "部品"),
    ("お絵かきボード 専用ペン 3本", [], "消耗品"),
    ("トミカ 収納ケース", [], "付属品"),
    ("積み木 50ピース", [], "本体"),
    ("ゲーム機 本体セット 専用ケース付", [], "本体"),
    ("ロボット用 追加モーター", [], "部品"),
    ("くるま", ["本商品だけでは遊べません"], "本体が別に要る品"),
    ("くるま", ["単3電池は別売りです。電池は付属していません"], "本体"),
])
def test_unit_of(name, features, want):
    assert pf.unit_of(name, features) == want


def test_single_use_and_kind():
    assert pf.is_single_use("アンパンマン シールブック") and not pf.is_single_use("積み木")
    assert pf.is_single_use("仮面ライダー B5ぬりえ")
    for again in ("スイスイおえかき 水ぬりえ", "BabyBus 水塗り絵図鑑", "トミカ 古河ロックドリル", "ピコトレ 暗算ドリル"):
        assert not pf.is_single_use(again)
    assert pf.kind_of(["games", "puzzle"]) == "game"
    assert pf.kind_of(["puzzle"]) == "puzzle" and pf.kind_of(["puzzle", "blocks"]) == "toy"
    assert pf.kind_of(["figures"]) == "figure" and pf.kind_of(["figures", "vehicles"]) == "toy"


def test_parse_play_ignores_other_lines():
    got = pf.parse_play("はい\n1 別=1 変=0 段=1 終=0\n2. 別=0 変=1 段=0 終=0\n3 別=2 変=0 段=0 終=0")
    assert got == {1: {"split": 1, "vary": 0, "step": 1, "end": 0}, 2: {"split": 0, "vary": 1, "step": 0, "end": 0}}


def _repo(tmp_path, *stems):
    (tmp_path / "data" / "articles").mkdir(parents=True)
    for s in stems:
        (tmp_path / "data" / "articles" / f"{s}.json").write_text(
            json.dumps({"product": {"asin": s[11:], "name": "積み木"}}), encoding="utf-8")
    return tmp_path


def _ask(calls):
    def ask(prompt, limit):
        calls.append(prompt)
        n = sum(1 for line in prompt.splitlines() if line[:2].rstrip(".").isdigit() and ". " in line[:4])
        return "\n".join(f"{i} 別=1 変=0 段=0 終=0" for i in range(1, n + 1))
    return ask


def test_fill_reads_only_new_or_rewritten(tmp_path):
    root = _repo(tmp_path, "2026-12-01-B0AAAAAAA1", "2026-12-01-B0AAAAAAA2")
    calls = []
    assert pf.fill(root, asin="B0AAAAAAA2", ask=_ask(calls), log=lambda s: None) == ["B0AAAAAAA2"]
    assert pf.fill(root, ask=_ask(calls), log=lambda s: None) == ["B0AAAAAAA1"]
    assert len(calls) == 2 and pf.pending(root) == []
    d = pf.load("B0AAAAAAA1", root)
    assert d["play"]["split"] == 1 and d["src"] == "2026-12-01-B0AAAAAAA1"
    # 書き直し (新しい日付の記事) だけ読み直す
    (root / "data" / "articles" / "2026-12-20-B0AAAAAAA1.json").write_text(
        json.dumps({"product": {"asin": "B0AAAAAAA1", "name": "積み木"}}), encoding="utf-8")
    assert pf.pending(root) == [("B0AAAAAAA1", "2026-12-20-B0AAAAAAA1")]


def test_unreadable_answer_is_not_saved(tmp_path):
    root = _repo(tmp_path, "2026-12-01-B0AAAAAAA1")
    assert pf.fill(root, ask=lambda p, n: "わかりません", log=lambda s: None) == []
    assert pf.load("B0AAAAAAA1", root) is None


def test_broken_answer_is_split_and_skipped():
    """同じ文字のくり返しで打ち切られた組は、割って読み、駄目な 1 品だけを諦める。"""
    def rows(q):
        if "bad" in q:
            raise pf._Loop("repeat limit")
        return {i: t for i, t in enumerate(q, 1)}
    assert pf._batched(rows, ["a", "b", "bad", "c"], lambda: None) == {1: "a", 2: "b", 4: "c"}


def test_load_rejects_broken_file(tmp_path):
    p = pf.path_of("B0AAAAAAA1", tmp_path)
    p.parent.mkdir(parents=True)
    p.write_text("{", encoding="utf-8")
    assert pf.load("B0AAAAAAA1", tmp_path) is None and pf.load("", tmp_path) is None
