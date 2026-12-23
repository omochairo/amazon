"""読み物の本文 (navi-brain#287) のテスト。Web・agy は呼ばない。"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

THIS_DIR = Path(__file__).resolve().parent
for _p in (str(THIS_DIR.parent), str(THIS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import article_story as st  # noqa: E402
import build_post  # noqa: E402
import quality_gate  # noqa: E402
import score_claims  # noqa: E402

BODY = "玉をのせて、ハンマーでたたく。1回では落ちません。もう1回たたくと沈み、3回目でゴトンと落ちて、下の受け皿に転がり出ます。" * 3
MD = f"""# パロは、3回たたくと玉が消える

## パロの🎮遊び方：3回たたくと玉が落ちる

{BODY}

## パロの⚙️しかけ：穴の内側のつめで止まる

{BODY}

### どの穴でも同じ速さ？ 板がななめなので変わる

{BODY}

## パロと🆚ほかのハンマートイの違い：たたいた後に転がり出る

| おもちゃ | たたいた後 |
|---|---|
| パロ | 転がり出る |
"""


def story(md=MD):
    s, problems = st.parse(md)
    assert problems == []
    return s


def test_parse_splits_name_joiner_emoji_heading():
    s = story()
    assert s["title"] == "パロは、3回たたくと玉が消える"
    assert [(x["joiner"], x["emoji"], x["heading"]) for x in s["sections"]] == [
        ("の", "🎮", "遊び方：3回たたくと玉が落ちる"),
        ("の", "⚙️", "しかけ：穴の内側のつめで止まる"),
        ("と", "🆚", "ほかのハンマートイの違い：たたいた後に転がり出る")]
    assert s["sections"][1]["subsections"][0]["heading"].startswith("どの穴でも")
    assert "転がり出る |" in s["sections"][2]["body"]
    assert st.problems_of(s) == []


@pytest.mark.parametrize("name", ["レゴ のりものをつくろう", "ナーフ Nシリーズ シャドーストーム", "ひとりでできるもん"])
def test_parse_names_with_particles_inside(name):
    s, problems = st.parse(f"# 題\n\n## {name}は👶何歳から？ 4歳は小さな車\n\n本文")
    assert problems == []
    assert (s["sections"][0]["joiner"], s["sections"][0]["heading"]) == ("は", "何歳から？ 4歳は小さな車")


def test_parse_reads_through_preface_and_code_fence():
    s, problems = st.parse("記事です。\n```markdown\n" + MD + "\n```")
    assert problems == [] and len(s["sections"]) == 3
    assert "```" not in st.plain_text(s)


@pytest.mark.parametrize("md, word", [
    ("本文だけ", "1 行目"),
    ("# 題\n\n前置き\n\n## パロの🎮遊び方：あ\n\n本文", "題のすぐ下"),
    ("# 題\n\n## 遊び方：絵文字も商品名も無い\n\n本文", "絵文字 1 つ"),
    ("# 題\n\n## パロの🎮遊び方：あ\n\n#### 深い\n\n本文", "H2 と、その下の H3 だけ"),
])
def test_parse_problems(md, word):
    assert any(word in p for p in st.parse(md)[1])


@pytest.mark.parametrize("old, new, word", [
    ("遊び方：3回たたくと玉が落ちる", "家庭での遊ばれ方", "決まり文句"),
    ("しかけ：穴の内側のつめで止まる", "しかけ：まとめ", "決まり文句"),
    ("遊び方：3回たたくと玉が落ちる", "消えた赤い玉のゆくえ", "話題だけ"),
    ("遊び方：3回たたくと玉が落ちる", "遊び方：" + "長" * 50, "長い"),
    ("もう1回たたくと沈み、", "今回の材料からはわかりませんが、", "裏方"),
    ("もう1回たたくと沈み、", "実際にわたしも遊んでみました。", "自分で遊んだ"),
    ("もう1回たたくと沈み、", "価格は3,980円です。", "値段"),
    ("もう1回たたくと沈み、", "[ここ](https://example.com)を見て、", "URL"),
    ("もう1回たたくと沈み、", "<b>強い</b>", "HTML"),
])
def test_content_problems(old, new, word):
    s, _ = st.parse(MD.replace(old, new))
    assert any(word in p for p in st.problems_of(s)), st.problems_of(s)


def test_coins_and_shapes_are_not_prices():
    s, _ = st.parse(MD.replace("もう1回たたくと沈み、", "100円玉ほどの大きさで、"))
    assert st.problems_of(s) == []


def test_material_numbers_and_copying():
    s = story(MD.replace("もう1回たたくと沈み、", "幅は17.3cm、玉は45個、"))
    assert st.problems_with_material(s, "", "幅173mm。玉は45個入り", "") == []
    assert any("45" in p for p in st.problems_with_material(s, "", "幅173mm", ""))
    assert any("出典の文の写し" in p for p in st.problems_with_material(story(), BODY, "", ""))
    assert any("手本の文の写し" in p for p in st.problems_with_material(story(), "", "", BODY))


def test_siblings_prefer_same_kind_over_rare_collab_word(tmp_path):
    names = [f"ベイブレードX BX-{i}" for i in range(9)] + ["サッカーボール 3号", "アガツマ 太鼓"] + ["積み木"] * 80
    for i, name in enumerate(names):
        (tmp_path / f"2026-01-01-B0AAAAAA{i:02d}.json").write_text(
            json.dumps({"product": {"name": name, "features": ["x"]}}, ensure_ascii=False), encoding="utf-8")
    (tmp_path / "2026-01-01-B0AAAAAA00.seo.json").write_text("{}", encoding="utf-8")
    got = [n for n, _ in st.siblings("B0ZZZZZZZZ", "アガツマ(AGATSUMA) ベイブレードX UX-00 サッカー 日本代表",
                                     articles_dir=tmp_path)]
    assert all(n.startswith("ベイブレードX") for n in got[:8]) and "サッカーボール 3号" in got
    assert "積み木" not in got


def test_best_window_skips_the_menu():
    text = "メニュー ログイン カート " * 200 + "パロの玉は3回で落ちる。" * 100 + "会社概要 採用 " * 300
    assert st._best_window(text, ["パロ"]).count("パロの玉は") > 50


def test_read_pages_drops_dead_and_duplicate():
    pages = {"a": ("ok", "本文。"), "b": ("dead", ""), "c": ("ok", "本文。"), "d": ("ok", "別。")}
    got = st.read_pages(list(pages), ["x"], fetch=lambda u, timeout: SimpleNamespace(
        status=pages[u][0], text=pages[u][1]))
    assert got == [("a", "本文。"), ("d", "別。")]


def test_save_images_skips_failures_and_clears_old(tmp_path):
    (tmp_path / "09.img.jpg").write_bytes(b"old")

    class Res:
        def __init__(self, raw):
            self.raw = raw

        def read(self, n):
            return self.raw[:n]

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def opener(req, timeout):
        if "bad" in req.full_url:
            raise OSError("x")
        return Res(b"<html>" if "html" in req.full_url else b"\xff\xd8jpeg")

    got = st.save_images(["https://m/ok.jpg", "https://m/bad.jpg", "https://m/html"], tmp_path, opener=opener)
    assert [Path(p).name for p in got] == ["01.img.jpg"]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["01.img.jpg"]


def test_guide_missing_is_none_and_thin_rule_is_added(tmp_path):
    assert st.load_guide(tmp_path) is None
    (tmp_path / "RULE.md").write_text("決まり", encoding="utf-8")
    (tmp_path / "RULE_THIN.md").write_text("短く", encoding="utf-8")
    assert st.load_guide(tmp_path) is None  # 手本が無ければ書かせない
    (tmp_path / "examples").mkdir()
    (tmp_path / "examples/1.md").write_text(MD, encoding="utf-8")
    guide = st.load_guide(tmp_path)
    assert "短く" not in st.build_prompt(guide, {"thin": False, "text": "x"})
    assert "短く" in st.build_prompt(guide, {"thin": True, "text": "x"})


def test_quality_gate_checks_story_only_when_present():
    assert quality_gate.check_story({}).passed
    assert quality_gate.check_story({"story": story()}).passed
    bad = quality_gate.check_story({"story": story(MD.replace("遊び方：3回たたくと玉が落ちる", "選ばれている理由：玉"))})
    assert not bad.passed and "決まり文句" in bad.message
    assert not quality_gate.check_tone({"narrative": {}, "story": story(MD.replace("もう1回", "すごいんだよ。"))}).passed


def test_score_claims_reads_story():
    view = score_claims.ScoreView(total_100=50, axes={"safety": 2.0})
    s = story(MD.replace("もう1回たたくと沈み、", "安全性が高いので、"))
    assert [h.section for h in score_claims.find_claims({"narrative": {}, "story": s}, view)] == ["story"] * 9


def test_apply_story_replaces_narrative_and_keeps_articles_without_it():
    data = {"product": {"name": "レシオ パロ"}, "narrative": {"closing": "x"}, "story": story(), "price_body_stale": True}
    build_post._apply_story(data)
    assert data["narrative"] == {} and data["price_body_stale"] is False
    assert data["story_md"].startswith("## <small>レシオ パロの</small>🎮 遊び方：3回たたくと玉が落ちる\n\n玉を")
    assert "## <small>レシオ パロと</small>🆚 ほかの" in data["story_md"]
    plain = {"product": {"name": "x"}, "narrative": {"closing": "x"}}
    build_post._apply_story(plain)
    assert plain == {"product": {"name": "x"}, "narrative": {"closing": "x"}}


def test_schema_accepts_story():
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads((THIS_DIR.parent.parent / "data/schema/article.schema.json").read_text(encoding="utf-8"))
    sub = dict(schema["properties"]["story"], definitions=schema["definitions"])
    jsonschema.validate(story(), sub)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"title": "題だけの本文"}, sub)


def _nums(text, material):
    s = story(MD.replace("もう1回たたくと沈み、", text))
    return st.problems_with_material(s, "", material, "")


def test_number_check_respects_decimal_point_and_unit():
    # 小数点を無視して「15」と「1.5」を同じ数字とみていた (レビューの指摘)
    assert any("1.5" in p for p in _nums("高さは1.5cm、", "高さ15cm"))
    assert any("150" in p for p in _nums("重さは150g、", "重さ15kg"))
    assert _nums("高さは15cm、", "高さ150mm") == []
    assert _nums("重さは500g、", "重さ0.5kg") == []
    assert _nums("幅は17.3cm、", "サイズ：173×50×30mm") == []
    assert _nums("約32×21.5cm、", "W320×D215×H235mm") == []
    assert _nums("１，２００ピースで、", "1200ピース") == []
    assert _nums("箱は32×22×23cm、", "PKGサイズ 320×220×230(mm)") == []
    assert _nums("約50×80cm、", "製品サイズ:49.99x79.98x14cm") == []
    assert any("90" in p for p in _nums("約50×90cm、", "製品サイズ:49.99x79.98x14cm"))
