"""賞の一覧と商品の突き合わせ (navi-brain#293)。番号 → 名前 → AI の順で、別の品に印を付けないこと。"""
from __future__ import annotations

import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import award_match as am  # noqa: E402
import awards as aw  # noqa: E402
from brand_normalizer import normalize  # noqa: E402


def item(asin, name, raw, jan=None, title="", said=(), game=False):
    return {"asin": asin, "name": name, "raw": raw, "brand": normalize(raw), "jan": jan, "title": title or f"{raw} {name}",
            "features": [], "said": set(said), "game": game}


LISTS = {
    "toyaward": [[2019, "優秀賞", "ねぇクマさん！はじめてのおしゃべりDX", "㈱アガツマ", []],
                 [2023, "優秀賞", "ねぇクマさん！お歌もきかせて！はじめてのおしゃべりDX", "㈱アガツマ", ["B0NEW00001"]],
                 [2025, "優秀賞", "ぴょこぷにゅシリーズ", "㈱タカラトミー", ["B0PIKA0001"]]],
    "goodtoy": [[2018, "", "スタッキングビーカー", "ダントーイ社（デンマーク）／株式会社ボーネルンド（東京都）", []],
                [2023, "", "マグビルドシリーズ", "株式会社キットウェル（大阪府）", []],
                [2025, "", "ピタリコ", "株式会社GNO（長崎県）", []]],
    "spieldesjahres": [[2024, "", "スカイチーム / SKY TEAM", "", []]],
    "libro": [["第13回", "大賞", "ねこずかん", "い書店", ["9784000000017"]]],
}


@pytest.fixture()
def root(tmp_path):
    for k, rows in LISTS.items():
        aw.write(k, {"checked_on": "2026-12-28", "rows": rows}, tmp_path)
    return tmp_path


def found(root, x):
    return {k: [(w.award, w.year) for w in v] for k, v in am.candidates(x, am.load_wins(root)).items() if v}


@pytest.mark.parametrize("x, want", [
    # 番号が同じ年の受賞だけを使う。名前だけなら旧型の 2019 年に当たってしまう品
    (item("B0NEW00001", "ねぇクマさん！はじめてのおしゃべりDX", "アガツマ"), {"id": [("toyaward", 2023)]}),
    (item("4000000011", "ねこずかん", "い書店", jan="9784000000017"), {"id": [("libro", "第13回")]}),
    (item("4000000099", "ねこずかん", "い書店", jan="9784000000099"), {}),            # 絵本は番号だけで決める
    (item("B0A", "ボーネルンド スタッキングビーカー", "ボーネルンド(BorneLund)"), {"name": [("goodtoy", 2018)]}),
    (item("B0A", "スタッキングビーカー", "無名の会社"), {}),                          # 会社が違う
    (item("B0A", "マグビルド スロープセット", "キットウェル"), {"ask": [("goodtoy", 2023)]}),
    # 売る会社と受賞した会社が違う品は、商品名か説明に賞の名前があるときだけ AI に聞く
    (item("B0A", "ピタリコ (Pita-Rico)", "LOTUS LIFE"), {}),
    (item("B0A", "ピタリコ (Pita-Rico)", "LOTUS LIFE", said=["goodtoy"]), {"ask": [("goodtoy", 2025)]}),
    # 会社の書いていない一覧は、ゲームだけ、題が入っているときだけ。名前が同じでも AI に聞く
    (item("B0A", "スカイチーム", "すごろくや", game=True), {"ask": [("spieldesjahres", 2024)]}),
    (item("B0A", "スカイチーム", "すごろくや"), {}),
])
def test_candidates(root, x, want):
    assert found(root, x) == want


@pytest.mark.parametrize("name, text, want", [
    ("ブロックス", "マテルゲーム ブロックス bgv45", True), ("ブロックス", "ナンバーブロックス", False), ("ブロックス", "ブロックストライゴン", False),
    ("ザッツ・ノット・ア・ハット!", "ザッツ ノット ア ハット 日本語版", True), ("Set", "settle in", False), ("Set", "dominoset", False),
    ("Set", "domino set 28", True), ("ごいた", "ポケモンごいた", True), ("セット", "ドミノセット 木のセット", True)])
def test_a_game_title_has_to_be_a_word_of_its_own(name, text, want):
    assert am._named(name, text) is want


def answers(reply):
    """["same"] = どの組にも same と答える / 文字 = そのまま返す / 例外 = 止まっている。"""
    asked = []

    def ask(prompt, max_tokens, schema=None):
        asked.append(prompt)
        if isinstance(reply, Exception):
            raise reply
        return reply if isinstance(reply, str) else json.dumps({k: reply[0] for k in schema["properties"]})
    return ask, asked


def run(root, monkeypatch, items, reply):
    monkeypatch.setattr(am, "items_of", lambda r: items)
    ask, asked = answers(reply)
    got = am.refresh(root, ask=ask)
    return got, asked, json.loads((root / aw.MARKS_PATH).read_text(encoding="utf-8"))


def test_the_top_prize_wins_when_one_item_took_two(root):
    """電池式と知育の両方の部門で、大賞と優秀賞をとった品がある。"""
    rows = [[2024, "大賞", "ことばずかん", "㈱アガツマ", []], [2024, "優秀賞", "ことばずかん", "㈱アガツマ", []]]
    aw.write("toyaward", {"checked_on": "2026-12-28", "rows": rows}, root)
    got = am.candidates(item("B0A", "ことばずかん", "アガツマ"), am.load_wins(root))["name"]
    assert [w.rank for w in got] == ["大賞"]


def test_the_same_pair_is_never_asked_twice(root, monkeypatch):
    items = [item("B0MAG00001", "マグビルド スロープセット", "キットウェル"), item("B0PIKA0001", "ぴょこぷにゅ ピカチュウ", "タカラトミー")]
    got, asked, d = run(root, monkeypatch, items, ["same"])
    assert len(asked) == 1 and "マグビルドシリーズ" in asked[0] and got["marks"] == 2
    # シリーズへの賞は、AI が same と答えても、番号が同じでも、シリーズと書く
    assert d["marks"] == {"B0MAG00001": [["goodtoy", 2023, "", 1]], "B0PIKA0001": [["toyaward", 2025, "優秀賞", 1]]}
    assert d["judged"] == {"B0MAG00001": {"goodtoy|2023|マグビルドシリーズ": "same"}}
    assert aw.marks_of("B0MAG00001", root) == [["goodtoy", 2023, "", 1]]
    _, asked, again = run(root, monkeypatch, items, ["other"])
    assert asked == [] and again == d


@pytest.mark.parametrize("reply", ["{", '{"1": "たぶん同じ"}', am.play_facts.ReadError("止まっている")])
def test_an_unreadable_answer_gives_no_mark_and_is_asked_again(root, monkeypatch, reply):
    items = [item("B0MAG00001", "マグビルド スロープセット", "キットウェル")]
    got, _, d = run(root, monkeypatch, items, reply)
    assert d == {"marks": {}, "judged": {}} and got["waiting"] == 1
    assert run(root, monkeypatch, items, ["series"])[2]["marks"] == {"B0MAG00001": [["goodtoy", 2023, "", 1]]}


def test_a_hand_corrected_answer_wins(root, monkeypatch):
    items = [item("B0MAG00001", "マグビルド スロープセット", "キットウェル")]
    _, _, d = run(root, monkeypatch, items, ["same"])
    d["judged"]["B0MAG00001"]["goodtoy|2023|マグビルドシリーズ"] = "other"
    am.write(d, root / aw.MARKS_PATH)
    assert run(root, monkeypatch, [*items, item("B0NEW00001", "おしゃべりDX", "アガツマ")], ["same"])[2]["marks"] == {
        "B0NEW00001": [["toyaward", 2023, "優秀賞", 0]]}


def test_a_sudden_drop_keeps_the_old_marks(root, monkeypatch, capsys):
    old = {f"B0{i:08d}": [["goodtoy", 2020, "", 0]] for i in range(10)}
    am.write({"marks": old, "judged": {}}, root / aw.MARKS_PATH)
    _, _, d = run(root, monkeypatch, [], ["same"])      # 記事が 1 本も読めない日
    assert d["marks"] == old and "前のまま残す" in capsys.readouterr().err


def test_pick_one_per_award():
    def win(award, year, rank):
        return am.Win(award, year, rank, "x", (), frozenset(), frozenset(), ())
    got = am._pick([(2, win("toyaward", 2025, "大賞"), False), (0, win("toyaward", 2024, "優秀賞"), False),
                    (0, win("toyaward", 2024, "大賞"), False), (1, win("goodtoy", 2019, ""), False),
                    (1, win("goodtoy", 2021, ""), False), (2, win("goodtoy", 2026, ""), True)])
    assert got == [["toyaward", 2024, "大賞", 0], ["goodtoy", 2021, "", 0]]


def test_the_committed_marks_point_at_real_winners():
    d = json.loads((am.REPO_ROOT / aw.MARKS_PATH).read_text(encoding="utf-8"))
    rows = {k: {(str(r[0]), r[1]) for r in aw.load(k)["rows"]} for k in aw.AWARDS}
    assert len(d["marks"]) >= 100
    for asin, marks in d["marks"].items():
        assert marks and all((str(y), rank) in rows[k] for k, y, rank, _ in marks), asin
        assert len({m[0] for m in marks}) == len(marks), asin
    assert all(a in am.ANSWERS for v in d["judged"].values() for a in v.values())
