"""別の商品の口コミを書き手に渡さない (experience_rejects・navi-brain#308)。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import build_jules_prompt  # noqa: E402
import experience_rejects as er  # noqa: E402
import writer_lane  # noqa: E402

ASIN = "B000000000"
GOOD, BAD = "積み木を並べて遊べます。", "高速道路の継ぎ目で突き上げ感があります。"


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    p = tmp_path / "rejects.json"
    p.write_text(json.dumps({"rejected": {ASIN: [{"key": er.text_key(BAD), "head": BAD[:10]}]}}), encoding="utf-8")
    monkeypatch.setattr(er, "REJECTS_PATH", p)
    er.load.cache_clear()
    yield p
    er.load.cache_clear()


def _write(tmp_path, *texts):
    d = tmp_path / "data" / "raw" / "per_asin" / ASIN
    d.mkdir(parents=True, exist_ok=True)
    (d / "experience.json").write_text(json.dumps(
        {"asin": ASIN, "snippets": [{"text": t, "usable_as": "paraphrase"} for t in texts]},
        ensure_ascii=False), encoding="utf-8")


def test_drop_rejected_keeps_original_and_other_asins(ledger):
    data = {"snippets": [{"text": GOOD}, {"text": BAD + " "}, "壊れた行"]}
    assert er.drop_rejected(ASIN, data)["snippets"] == [{"text": GOOD}, "壊れた行"]
    assert len(data["snippets"]) == 3
    assert er.rejected_positions(ASIN, data) == [1]
    assert er.drop_rejected("B000000001", data) is data


@pytest.mark.parametrize("data", [None, [], {}, {"snippets": None}])
def test_broken_shapes_pass_through(ledger, data):
    assert er.drop_rejected(ASIN, data) == data
    assert er.rejected_positions(ASIN, data) == []


def test_missing_or_broken_ledger_drops_nothing(tmp_path):
    broken = tmp_path / "x.json"
    broken.write_text("[]", encoding="utf-8")
    data = {"snippets": [{"text": BAD}]}
    for p in (tmp_path / "none.json", broken):
        assert er.drop_rejected(ASIN, data, p) == data


def test_note_names_the_rejected_text(ledger, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _write(tmp_path, GOOD, BAD)
    note = build_jules_prompt._experience_note(ASIN, from_file=True)
    assert "別の商品の話と確かめた" in note and BAD[:10] in note
    _write(tmp_path, GOOD)
    assert "別の商品の話と確かめた" not in build_jules_prompt._experience_note(ASIN, from_file=True)


@pytest.mark.parametrize("texts,packed", [((GOOD, BAD), True), ((BAD,), False)])
def test_embedded_prompt_never_carries_rejected_text(ledger, tmp_path, monkeypatch, texts, packed):
    monkeypatch.chdir(tmp_path)
    _write(tmp_path, *texts)
    item = {"asin": ASIN, "title": "積み木", "features": []}
    (tmp_path / "data" / "raw" / "per_asin" / ASIN / "amazon.json").write_text(
        json.dumps({"asin": ASIN, "item": item}, ensure_ascii=False), encoding="utf-8")
    for name in ("amazon", "rakuten_matched", "yahoo_matched"):
        (tmp_path / "data" / "raw" / f"{name}.json").write_text("{}", encoding="utf-8")
    read = build_jules_prompt._read
    monkeypatch.setattr(build_jules_prompt, "_read",
                        lambda p: "" if p.endswith(".md") else read(p))
    prompt = build_jules_prompt.build_prompt(ASIN)
    assert BAD not in prompt and BAD[:10] not in prompt
    assert (writer_lane.EXPERIENCE_MARK in prompt) is packed


def test_mining_counts_only_usable_material(ledger, tmp_path):
    import mine_experience
    _write(tmp_path, GOOD, BAD)
    path = tmp_path / "data" / "raw" / "per_asin" / ASIN / "experience.json"
    assert mine_experience._snippet_count(path) == 1


def test_only_rejected_material_counts_as_none(ledger, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _write(tmp_path, BAD)
    assert build_jules_prompt._experience_note(ASIN) == ""
    assert "すべて別の商品の話" in build_jules_prompt._experience_note(ASIN, from_file=True)
    assert writer_lane.experience_info(ASIN)[0] is False
    _write(tmp_path, BAD, GOOD)
    assert writer_lane.experience_info(ASIN)[0] is True


def test_shipped_ledger_shape():
    data = json.loads((Path(er.__file__).resolve().parent.parent / "data" / "experience_rejects.json")
                      .read_text(encoding="utf-8"))
    assert data["rejected"]
    for asin, rows in data["rejected"].items():
        assert len(asin) == 10 and rows
        assert all(len(r["key"]) == 16 and r["head"] for r in rows)


def test_marked_snippet_is_dropped_without_ledger_entry(ledger):
    """掘るときに付いた「別の商品」の印も、台帳と同じく外す。"""
    data = {"snippets": [{"text": GOOD}, {"text": "別の物の話", "about_other": "別のおもちゃ"}]}
    assert er.rejected_positions("B000000001", data) == [1]
    assert er.drop_rejected("B000000001", data)["snippets"] == [{"text": GOOD}]
    assert len(data["snippets"]) == 2
