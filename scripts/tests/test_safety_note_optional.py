"""安全性の欄 (narrative.safety_note) は任意 (navi-brain#287)。

必須で 120 字を求めると、書くことの無い商品にも説明書の写しのような注意文が入る。
"""
import copy
import json
import pathlib
import sys

import jsonschema

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import quality_gate  # noqa: E402

ARTICLE = json.loads(
    (ROOT / "scripts/tests/fixtures/rewrite_gate/gate_pass_article.json").read_text(encoding="utf-8"))
SCHEMA = json.loads((ROOT / "data/schema/article.schema.json").read_text(encoding="utf-8"))


def _article(**narrative):
    art = copy.deepcopy(ARTICLE)
    art["narrative"].pop("safety_note", None)
    art["narrative"].update(narrative)
    return art


def _narrative_errors(art):
    return [e.message for e in jsonschema.Draft7Validator(SCHEMA).iter_errors(art)
            if list(e.absolute_path)[:1] == ["narrative"]]


def test_article_without_safety_note_passes():
    art = _article()
    assert _narrative_errors(art) == []
    assert quality_gate.check_narrative(art, "").passed


def test_short_safety_note_costs_nothing():
    art = _article(safety_note=["耐荷重は80kgと表示されています。", "音量は大小の2段階で切り替えられます。"])
    assert _narrative_errors(art) == []
    assert quality_gate.check_narrative(art, "").score == quality_gate.check_narrative(_article(), "").score


def test_other_sections_are_still_required():
    art = _article()
    del art["narrative"]["daily_use"]
    assert _narrative_errors(art)
    assert not quality_gate.check_narrative(art, "").passed
