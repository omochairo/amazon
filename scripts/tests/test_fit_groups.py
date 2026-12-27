"""「わが家に合う？」の 3 つの組 (navi-brain#293)。AI は偽物を渡す。"""
from __future__ import annotations

import json
import pathlib
import sys

import pytest
from jinja2 import Environment, FileSystemLoader

SCRIPTS = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import decide_panel as dp  # noqa: E402
import fit_groups as fg  # noqa: E402
import play_facts as pf  # noqa: E402
import score_calculator as sc  # noqa: E402


@pytest.mark.parametrize("name, nodes, texts, want", [
    ("ベイブレードX BX-53 オールインワンセット", ["改造対戦型トイ"], [], ["link"]),
    ("DXマイスドライバー", [], [], ["link"]),
    ("トミカ・プラレールブロック 救急車", ["ブロック"], [], []),
    ("仮面ライダーゼッツ B5ぬりえ", ["ぬりえ"], [], []),
    ("たまごっちパラダイス", ["ハンドヘルドゲーム", "たまごっち"], ["単4 × 2（別売）"], ["digital"]),
    ("Tamagotchi Pop!", ["たまごっち"], ["［使用電池］電池・不要"], []),
    ("GOKEI たまごっちパラダイス 保護ケース", ["たまごっち"], [], []),
    ("水感スクイーズ ひよこ", ["スクイーズ"], [], ["touch"]),
    ("ピタリコ", ["フィジェットトイセット", "ブロック"], [], []),
    ("電動プッシュポップゲーム", ["スクイーズ"], [], []),
    ("積み木 50ピース", ["積み木"], [], []),
])
def test_candidates(name, nodes, texts, want):
    assert fg.candidates(name, nodes, texts) == want


def test_group_only_when_rule_and_ai_agree():
    assert fg.agreed(["link"], "A") == "link" and fg.agreed(["link", "digital"], "B") == "digital"
    assert fg.agreed(["link"], "H") == "" and fg.agreed([], "A") == ""
    assert fg.parse_class("1=A\n2 = Z\nはい\n3：D") == {1: "A", 2: "Z", 3: "D"}
    letters = [g.letter for g in fg.GROUPS.values()]
    assert len(set(letters)) == len(letters) and all(f"\n{x} = " in fg.CLASS_PROMPT for x in letters)


def row(need=(), more=(), alone="不明", box=(), blind=False):
    return {"要る物": list(need), "広がる物": list(more), "単体で遊べる": alone, "中身": list(box), "ランダム": blind}


BEY = "ベイ6個入り。遊ぶには別売りのランチャーとスタジアムが必要です。単3電池2本が別に必要です。"


def test_link_keeps_only_names_written_in_the_text():
    got = fg.clean_link(row(["ランチャー", "スタジアム", "単3電池2本"], box=["ベイ6個"]), BEY)
    assert got == {"need": ["ランチャー", "スタジアム"], "box": ["ベイ6個"]}
    assert fg.clean_link(row(["グリップ"]), BEY) == {}                      # 文に無い名前
    assert fg.clean_link(row(alone="はい"), BEY) == {}                      # 食い違うときは「遊べる」と言わない
    assert fg.clean_link(row(["ランチャー"], alone="はい"), BEY)["need"] == ["ランチャー"]
    assert fg.clean_link(row(["スタジアム"]), "赤いスタジアムの絵が目印です。") == {}      # 要るとは書いていない


def test_link_weapon_is_playable_and_grows_with_the_belt():
    text = "トリガーで攻撃音が鳴る。別売りのDXマイスドライバーに付けられる。変身遊びには別売りのベルトが要る。"
    got = fg.clean_link(row(["DXマイスドライバー", "ベルト"], alone="はい"), text)
    assert got == {"alone": 1, "more": ["DXマイスドライバー"]}      # 名前のあるベルトと「ベルト」は 1 つにまとめる


def test_things_in_the_box_are_not_partners():
    text = "DXマイスドライバー＆剣セット｜ベルトと武器が揃うセットです。ベルトと武器の連動が楽しい。別売りのエグズと連動する。"
    assert fg.clean_link(row(more=["ベルト", "武器", "エグズ"], alone="はい"), text) == {"alone": 1, "more": ["エグズ"]}


def test_names_cut_in_the_middle_are_dropped():
    text = "プラレール車両が別に必要です。セット内容はレール、橋脚、踏切です。情景は別売りです。"
    got = fg.clean_link(row(["プラ", "プラレール車両", "車両", "情景"], box=["レール", "橋脚"]), text)
    assert got == {"need": ["プラレール車両"], "box": ["レール", "橋脚"]}


def test_long_stadium_name_is_shortened():
    text = "遊ぶにはベイブレードエックスシリーズ専用スタジアムが必要です。"
    assert fg.clean_link(row(["ベイブレードエックスシリーズ専用スタジアム"]), text) == {"need": ["専用スタジアム"]}


def art(name, features=(), story="", material=""):
    return {"product": {"asin": "B0TEST0001", "name": name, "features": list(features)},
            "technical_specs": {"material": material}, "narrative": {"daily_use": story}}


def test_digital_counts_words_and_skips_negatives():
    got = fg.read_rules("digital", art("すみっコぐらしパソコン", [
        "200メニュー以上を収録", "学習メニューがたっぷり", "カメラ機能はありません", "音量調整ができる", "インターネットには繋がりません"]), None)
    assert got == {"can": ["お勉強"], "amount": "200メニュー以上", "net": 0, "volume": 1}
    assert fg.read_rules("digital", art("たまごっち", ["第2世代のプログラミングで復活", "一部英語表記あり", "お世話して育てる"]), None) == {"can": ["育てる"]}


def test_touch_does_not_borrow_words_from_rivals():
    a = art("最硬スクイーズ", ["固い握りごたえ", "ゆっくり元に戻る", "2個セット", "水洗いできます"],
            "やわらかな水感スクイーズとは異なります。水感を求めるなら別の品が向いています。水感タッチの競合もあります。")
    assert fg.read_rules("touch", a, None) == {"feel": ["かため"], "back": "ゆっくり", "count": 2, "wash": 1}


# ---------------------------------------------------------------- 表示

def score(level=3):
    base = {"maker_level": level, "award": 0, "edu": 2, "split": 0, "vary": 0, "step": 0, "end": 0, "part": 0}
    t = sc.total(base)
    return sc.ScoreResult(total_100=t, ivs_score=round(t / 20, 2), breakdown=base, labels={"edu": [], "award": "", "unit": "本体", "kind": "toy"})


def panel(tmp_path, article, facts, level=3, months=72):
    if facts is not None:
        pf.save("B0TEST0001", {"v": 1, "src": "x", "kind": "toy", "play": {}, **facts}, tmp_path)
    return dp.build(article, score(level), asin="B0TEST0001", age_months=months, usual={}, brand="タカラトミー", repo_root=tmp_path)


def html(p):
    env = Environment(loader=FileSystemLoader(str(SCRIPTS / "templates")))
    return str(env.get_template("decide_panel.j2").module.fit(p["fit"], p["lead"]))


def test_need_is_shown_as_an_addition(tmp_path):
    p = panel(tmp_path, art("BX-50 ランダムブースター"), {"group": "link", "fit": {"need": ["ランチャー", "スタジアム"], "blind": 1}})
    assert [w for _, w in p["lead"]["chips"]] == ["この商品", "ランチャー", "スタジアム"]
    assert p["fit"][0]["value"] == "選べない"
    out = html(p)
    assert out.count("<i>＋</i>") == 2 and "dp-lead--need" in out and "\n\n" not in out


def test_part_never_says_it_plays_alone(tmp_path):
    p = panel(tmp_path, art("プラレール 直線レール"), {"group": "link", "fit": {"alone": 1}})
    assert p["lead"]["tone"] == "need" and [w for _, w in p["lead"]["chips"]] == ["この商品", "本体"]
    assert "使うには" not in [t["name"] for t in p["fit"]]      # 同じことを 2 回言わない


def test_alone_with_partners(tmp_path):
    p = panel(tmp_path, art("DX変身アイテム"), {"group": "link", "fit": {"alone": 1, "more": ["DXベルト"]}})
    assert p["lead"]["answer"] == "これだけで遊べる" and "DXベルト" in p["lead"]["sub"] and "✅" in html(p)


def test_touch_shows_feel_and_only_verified_makers(tmp_path):
    a = art("もちもちスクイーズ", ["もちもちの感触", "ゆっくり元に戻る"], material="シリコン素材")
    p = panel(tmp_path, a, {"group": "touch"})
    assert [w for _, w in p["lead"]["chips"]] == ["もちもち"] and p["lead"]["sub"] == "ゆっくり戻る"
    assert ("作り手", "タカラトミー") in [(t["name"], t["value"]) for t in p["fit"]] and "dp-lead--slow" in html(p)
    q = panel(tmp_path, a, {"group": "touch"}, level=1)
    assert "作り手" not in [t["name"] for t in q["fit"]] and ("素材", "シリコーン") in [(t["name"], t["value"]) for t in q["fit"]]


def test_digital_with_an_adapter_does_not_say_no_power(tmp_path):
    a = {**art("おしゃべりパソコン", ["学習メニュー"]), "technical_specs": {"other": ["電池不要", "ACアダプター付属"]}}
    tiles = {t["name"]: t["value"] for t in panel(tmp_path, a, {"group": "digital"})["fit"]}
    assert tiles["電源"] == "ACアダプター" and "電池" not in tiles


@pytest.mark.parametrize("facts", [None, {}, {"group": ""}, {"group": "link", "fit": {}}, {"group": "digital"}])
def test_without_an_answer_the_old_tiles_stay(tmp_path, facts):
    a = {**art("おもちゃ"), "technical_specs": {"other": ["電池不要"]}}
    p = panel(tmp_path, a, facts)
    assert p["lead"] is None and {t["name"] for t in p["fit"]} == {"対象年齢", "電池"}


def test_groups_do_not_touch_the_score(tmp_path):
    """総合点と「同じ種類のふつう」の種類は、組を足しても変わらない。"""
    import brand_normalizer as bn
    a = art("ベイブレードX BX-01")
    before = {"v": 1, "src": "x", "kind": "toy", "play": {"split": 1, "vary": 1, "step": 0, "end": 0}}
    got = []
    for facts in (before, {**before, "group": "link", "fit": {"need": ["スタジアム"]}}):
        pf.save("B0TEST0001", facts, tmp_path)
        got.append(sc.calculate(a, bn.normalize("タカラトミー"), asin="B0TEST0001", repo_root=tmp_path))
    assert got[0] == got[1] and got[1].labels["kind"] == "toy"


# ---------------------------------------------------------------- 読み取りの回し方

def repo(tmp_path, names):
    (tmp_path / "data" / "articles").mkdir(parents=True)
    for i, name in enumerate(names):
        asin = f"B0TEST000{i}"
        (tmp_path / "data" / "articles" / f"2026-01-01-{asin}.json").write_text(
            json.dumps({"product": {"asin": asin, "name": name, "features": ["遊ぶには別売りのスタジアムが必要"]}}), encoding="utf-8")
    return tmp_path


def fake(calls, letter="A", answer=None):
    def ask(prompt, limit, schema=None):
        calls.append(prompt)
        if schema:
            return answer if answer is not None else json.dumps(row(["スタジアム"]), ensure_ascii=False)
        n = sum(1 for line in prompt.splitlines() if line[:2].rstrip(".").isdigit() and ". " in line[:4])
        if prompt.startswith(fg.CLASS_PROMPT):
            return "\n".join(f"{i}={letter}" for i in range(1, n + 1))
        return "\n".join(f"{i} 別=1 変=0 段=0 終=0" for i in range(1, n + 1))
    return ask


def test_new_article_gets_play_and_group_in_one_go(tmp_path):
    root, calls = repo(tmp_path, ["ベイブレードX BX-01", "積み木"]), []
    assert len(pf.fill(root, ask=fake(calls), log=lambda *_: None)) == 2
    assert pf.load("B0TEST0000", root)["group"] == "link" and pf.load("B0TEST0000", root)["fit"] == {"need": ["スタジアム"]}
    assert "group" not in pf.load("B0TEST0001", root)      # 候補でない品には聞かない・残さない
    assert pf.pending(root) == []


def test_old_facts_only_gain_the_group(tmp_path):
    """点の事実を読んである品は、組と目安だけを足す (読み直すと点が動くため)。"""
    root, calls = repo(tmp_path, ["ベイブレードX BX-01"]), []
    old = {"v": 1, "src": "2026-01-01-B0TEST0000", "kind": "toy", "play": {"split": 0, "vary": 1, "step": 1, "end": 0}}
    pf.save("B0TEST0000", old, root)
    assert pf.fill(root, ask=fake(calls), log=lambda *_: None) == ["B0TEST0000"]
    got = pf.load("B0TEST0000", root)
    assert {k: got[k] for k in old} == old and got["group"] == "link"
    assert not any("別 = 別々の遊び" in c for c in calls)


@pytest.mark.parametrize("answer, want", [("D=D", {1: "D"}), ("D", {1: "D"}), ("1=D", {1: "D"}), ("わかりません", {})])
def test_single_item_answer(answer, want):
    """記事レーンは 1 品ずつ聞く。そのとき番号の代わりに記号を書いてくる。"""
    assert pf.read_classes(["スクイーズ"], lambda *_: answer) == want


def test_disagreement_is_remembered_and_broken_answer_is_retried(tmp_path):
    root = repo(tmp_path, ["ベイブレードX BX-01"])
    pf.fill(root, ask=fake([], answer="{こわれた"), log=lambda *_: None)
    assert pf.load("B0TEST0000", root) and pf.pending(root)      # 点の事実は残り、組は次の回に読む
    pf.fill(root, ask=fake([], letter="H"), log=lambda *_: None)
    assert pf.load("B0TEST0000", root)["group"] == "" and pf.pending(root) == []
