"""書き直しのとき、公開中の判定を書き手に渡す (build_jules_prompt._verdict_note)。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import build_jules_prompt  # noqa: E402

ASIN = "B000VER001"


def _article(d, date, verdict):
    (d / f"{date}-{ASIN}.json").write_text(
        json.dumps({"slug": f"{date}-{ASIN}", "verdict": verdict}, ensure_ascii=False), encoding="utf-8")


def test_new_article_gets_no_note(tmp_path):
    assert build_jules_prompt._verdict_note(ASIN, str(tmp_path)) == ""


def test_rewrite_keeps_the_newest_published_headline(tmp_path):
    _article(tmp_path, "2026-06-01", {"headline": "前の判定"})
    _article(tmp_path, "2026-09-01", {"headline": "ギフト用途なら買い、紛失が気になる家庭は一考"})
    note = build_jules_prompt._verdict_note(ASIN, str(tmp_path))
    assert "- ギフト用途なら買い、紛失が気になる家庭は一考\n" in note
    assert "前の判定" not in note


@pytest.mark.parametrize("verdict", [None, {}, {"headline": ""}, {"headline": 3}])
def test_old_article_without_headline(tmp_path, verdict):
    _article(tmp_path, "2026-06-01", verdict)
    assert build_jules_prompt._verdict_note(ASIN, str(tmp_path)) == ""
