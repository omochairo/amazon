"""読み物の本文 (navi-brain#287) のテスト。"""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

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
STORY = {"title": "パロは、3回たたくと玉が消える", "sections": [
    {"joiner": "の", "emoji": "🎮", "heading": "遊び方：3回たたくと玉が落ちる", "body": BODY},
    {"joiner": "と", "emoji": "🆚", "heading": "ほかとの違い：たたいた後に転がり出る", "body": BODY,
     "subsections": [{"heading": "どの穴でも同じ速さ？", "body": BODY}]},
]}


def story(heading=None, add=""):
    s = copy.deepcopy(STORY)
    if heading:
        s["sections"][0]["heading"] = heading
    s["sections"][0]["body"] += add
    return s


def test_good_story_passes():
    assert st.problems_of(story()) == []
    assert st.problems_of(story(add="100円玉ほどの大きさです。")) == []


@pytest.mark.parametrize("heading, add, word", [
    ("家庭での遊ばれ方", "", "決まり文句"),
    ("消えた赤い玉のゆくえ", "", "話題だけ"),
    ("遊び方：" + "長" * 50, "", "長い"),
    (None, "今回の材料からはわかりません。", "裏方"),
    (None, "実際にわたしも遊んでみました。", "自分で遊んだ"),
    (None, "<b>強い</b>", "HTML"),
    (None, "[ここ](https://example.com/)", "自分のサイト"),
])
def test_content_problems(heading, add, word):
    issues = st.problems_of(story(heading, add))
    assert any(word in p for p in issues), issues


def test_price_needs_a_date_in_the_same_section():
    assert any("時点" in p for p in st.problems_of(story(add="店の値段は3,980円です。")))
    assert st.problems_of(story(add="2026年12月24日時点で、店の値段は3,980円、在庫なしです。")) == []
    other = story(add="店の値段は3,980円です。")
    other["sections"][1]["body"] += "2026年12月24日時点の話です。"  # 別の節の日付では足りない
    assert any("時点" in p for p in st.problems_of(other))


def test_own_links_are_allowed():
    assert st.problems_of(story(add="[セット](/products/b0hnj8ckr7/)と[比べた記事](https://omcha.jp/x/)")) == []


def test_quality_gate_checks_story_only_when_present():
    assert quality_gate.check_story({}).passed
    assert quality_gate.check_story({"story": story()}).passed
    assert not quality_gate.check_story({"story": story("選ばれている理由：玉")}).passed
    assert not quality_gate.check_tone({"narrative": {}, "story": story(add="すごいんだよ。")}).passed


def test_score_claims_reads_story():
    view = score_claims.ScoreView(total_100=50, axes={"safety": 2.0})
    hits = score_claims.find_claims({"narrative": {}, "story": story(add="安全性が高いおもちゃです。")}, view)
    assert [h.section for h in hits] == ["story"]


def test_apply_story_replaces_narrative_and_keeps_articles_without_it():
    data = {"product": {"name": "レシオ パロ"}, "narrative": {"closing": "x"}, "story": story(), "price_body_stale": True}
    build_post._apply_story(data)
    assert data["narrative"] == {} and data["price_body_stale"] is False
    assert data["story_md"].startswith("## <small>レシオ パロの</small>🎮 遊び方：3回たたくと玉が落ちる\n\n玉を")
    assert "### どの穴でも同じ速さ？\n\n玉を" in data["story_md"]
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
