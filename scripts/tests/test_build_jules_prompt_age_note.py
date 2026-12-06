"""書き手への指示に、メーカー公式で確かめた対象年齢を渡す (build_jules_prompt._age_note)。

表示は age_overrides.json で上書きされても、本文・FAQ は書き手の文のまま残るので、
書き直しのときに確認済みの年齢へ揃えさせる (2026-12-06)。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import build_jules_prompt  # noqa: E402


def _overrides(tmp_path: Path, entries: dict) -> Path:
    p = tmp_path / "age_overrides.json"
    p.write_text(json.dumps({"overrides": entries}, ensure_ascii=False), encoding="utf-8")
    return p


def test_note_has_label_source_and_quote(tmp_path):
    p = _overrides(tmp_path, {"B000AGE001": {"age_min_months": 36, "source": "https://example.jp/a",
                                             "quote": "対象年齢：3歳～"}})
    note = build_jules_prompt._age_note("B000AGE001", p)
    assert "3歳以上" in note
    assert "https://example.jp/a" in note
    assert "対象年齢：3歳～" in note
    assert "product.target_age" in note


def test_no_entry_or_no_source_is_empty(tmp_path):
    p = _overrides(tmp_path, {"B000AGE002": {"age_min_months": 36}})
    assert build_jules_prompt._age_note("B000AGE002", p) == ""
    assert build_jules_prompt._age_note("B000AGE003", p) == ""


def test_months_label(tmp_path):
    p = _overrides(tmp_path, {"B000AGE004": {"age_min_months": 18, "source": "https://example.jp/b"}})
    assert "18ヶ月以上" in build_jules_prompt._age_note("B000AGE004", p)


def test_missing_file_is_empty(tmp_path):
    assert build_jules_prompt._age_note("B000AGE005", tmp_path / "nope.json") == ""
