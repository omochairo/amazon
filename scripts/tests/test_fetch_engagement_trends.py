"""変わり種のフィードは火曜に 1 件だけ (navi-brain#303)。"""
import pathlib
import sys
from datetime import datetime

import pytest

pytest.importorskip("feedparser")
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import fetch_engagement_trends as t  # noqa: E402


@pytest.mark.parametrize("day,expected", [(5, 1), (6, 0)])  # 2027-01-05 は火曜
def test_variety_source_is_one_item_on_tuesday(monkeypatch, day, expected):
    now = datetime(2027, 1, day, 5, 30, tzinfo=t.JST)
    monkeypatch.setattr(t, "SOURCES", {"dowjones_japanlife": {"url": "x", "mode": "variety_inject"}})
    monkeypatch.setattr(t.time, "sleep", lambda s: None)
    monkeypatch.setattr(t, "fetch_feed", lambda *a, **k: [
        {"title": f"日本の工芸 {i}", "summary": "", "link": "", "published_at": "", "_published_dt": now}
        for i in range(3)])
    assert len(t.collect_candidates(now)["candidates"]) == expected
