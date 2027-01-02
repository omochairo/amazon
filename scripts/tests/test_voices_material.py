"""Muse の購入者の声を書き手に渡す注記 (navi-brain#185 U3) のテスト。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import build_jules_prompt as bjp  # noqa: E402
import record_asin_origin as rao  # noqa: E402

ASIN = "B0TESTV001"
TODAY = "2026-12-10"


def voices(**kw):
    d = {"asin": ASIN, "collected_on": "2026-12-09", "show_until": "2027-06-07", "origin": "MUSE-301",
         "subject": "", "scope": "Instagram の投稿と購入者のブログ", "excluded_promotions": 2,
         "searched_posts": 20,
         "good": [{"text": "難易度が段階的で長く遊べる", "count": 3, "where": "購入者のブログ"}],
         "concerns": [{"text": "基本は 1 人用で複数人では遊べない", "count": 2, "where": "Amazon レビュー"}],
         "age": [{"text": "6 歳の子が一人で進められた", "count": 1, "where": "Instagram"}]}
    d.update(kw)
    return d


@pytest.fixture()
def repo(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    return tmp_path


def put(repo, d, where="per_asin"):
    p = (repo / "data/raw/per_asin" / ASIN / bjp.VOICES_MATERIAL if where == "per_asin"
         else repo / "hugo/data/voices" / f"{ASIN}.json")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")


def test_none_without_files(repo):
    assert bjp.voices_material(ASIN, today=TODAY) is None
    assert bjp._voices_note(ASIN, today=TODAY) == ""


def test_page_voices_win_over_material(repo):
    put(repo, voices(origin="MUSE-001"), "hugo")
    put(repo, voices(origin="MUSE-002"))
    assert bjp.voices_material(ASIN, today=TODAY)["origin"] == "MUSE-001"


def test_material_used_when_no_page_voices(repo):
    put(repo, voices())
    assert bjp.voices_material(ASIN, today=TODAY)["origin"] == "MUSE-301"


@pytest.mark.parametrize("bad", [
    {"show_until": "2026-12-09"},          # 期限切れ
    {"good": [], "concerns": [], "age": []},   # 声が 1 件も無い
    {"asin": "B0OTHER0001"},               # 別の商品
])
def test_unusable_voices_are_ignored(repo, bad):
    put(repo, voices(**bad))
    assert bjp.voices_material(ASIN, today=TODAY) is None


def test_broken_page_voices_fall_back_to_material(repo):
    p = repo / "hugo/data/voices" / f"{ASIN}.json"
    p.parent.mkdir(parents=True)
    p.write_text("{broken", encoding="utf-8")
    put(repo, voices())
    assert bjp.voices_material(ASIN, today=TODAY)["origin"] == "MUSE-301"


def test_note_lists_rows_and_forbids_using_as_source(repo):
    put(repo, voices())
    note = bjp._voices_note(ASIN, today=TODAY)
    assert note.startswith(bjp.VOICES_MARK)
    assert "難易度が段階的で長く遊べる（3 件・購入者のブログ）" in note
    assert "基本は 1 人用で複数人では遊べない（2 件・Amazon レビュー）" in note
    assert "年齢の実感:" in note
    assert "supporting_source_ids" in note and "出典になりません" in note
    # 1 件の声を傾向として書かせない (件数に合わせた言い方)
    assert "1 件は「〜という声もある」まで" in note


@pytest.mark.parametrize("about,warned", [("", False), ("／シリーズ全体の声", True), ("／旧型・別の版の声", True),
                                          ("／色違い・別サイズの声", True)])
def test_note_asks_to_name_related_product_voices(repo, about, warned):
    put(repo, voices(age=[{"text": "6 歳の子が一人で進められた", "count": 1, "where": f"ヨドバシのレビュー{about}"}]))
    assert ("この商品そのものの声ではありません" in bjp._voices_note(ASIN, today=TODAY)) is warned


def test_note_says_no_concerns_found_only_with_searched_posts(repo):
    put(repo, voices(concerns=[]))
    assert "20 件の投稿を確認して、不満の声は見つかっていない" in bjp._voices_note(ASIN, today=TODAY)
    put(repo, voices(concerns=[], searched_posts=None))
    note = bjp._voices_note(ASIN, today=TODAY)
    assert "気になる点: まだ確かめられていない" in note
    assert "見つかっていない" not in note


def test_concerns_only_voices_reach_the_writer(repo):
    put(repo, voices(good=[]))
    note = bjp._voices_note(ASIN, today=TODAY)
    assert "気になる点:" in note and "良い点" not in note


def test_prompt_includes_note_and_not_raw_material(repo, monkeypatch):
    """build_prompt は声を注記で渡し、per_asin の JSON としては重ねない。"""
    put(repo, voices())
    per = repo / "data/raw/per_asin" / ASIN
    (per / "amazon.json").write_text(json.dumps({"item": {"asin": ASIN, "title": "テスト"}}), encoding="utf-8")
    for name in ("AGENTS.md",):
        (repo / name).write_text("AGENTS", encoding="utf-8")
    (repo / "jules").mkdir()
    (repo / "jules" / "PROMPT_TEMPLATE.md").write_text("TEMPLATE", encoding="utf-8")
    monkeypatch.setattr(bjp, "_sources_note", lambda *a, **k: "")
    monkeypatch.setattr(bjp, "_amazon_item", lambda asin: {"asin": asin, "title": "テスト"})
    prompt = bjp.build_prompt(ASIN, today=TODAY)
    assert bjp.VOICES_MARK in prompt
    assert f"--- per_asin/{bjp.VOICES_MATERIAL} ---" not in prompt
    assert "--- per_asin/amazon.json ---" in prompt


def test_origin_record_keeps_voices_flag():
    r = rao.make_record(ts="t", run_id="r", workflow="w", asin=ASIN, pool="sourced-backlog",
                        source_keyword=None, voices_in_prompt=True)
    assert r["voices_in_prompt"] is True
    r = rao.make_record(ts="t", run_id="r", workflow="w", asin=ASIN, pool="sourced-backlog", source_keyword=None)
    assert "voices_in_prompt" not in r
