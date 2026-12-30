"""--single-day は終端の 1 日だけを取る (navi-brain#301。--days 1 は 2 日窓で、日次の合計が約 2 倍になっていた)。"""
import sys
from datetime import date, timedelta

import pytest

import scripts.fetch_gsc as fg


def _run(monkeypatch, tmp_path, *argv):
    got = {}

    def fake(site, cid, sec, tok, days, delay, end_date=None, start_date=None, *rest):
        got.update(start=start_date, end=end_date)
        return {"totals": dict.fromkeys(("queries", "pages", "combos", "truncated_pages",
                                         "truncated_queries", "truncated_combos"), 0), "opportunity_pages": []}

    monkeypatch.setattr(fg, "fetch", fake)
    monkeypatch.setattr(sys, "argv", ["x", "--site-url", "s", "--client-id", "c", "--client-secret", "d",
                                      "--refresh-token", "t", "--out", str(tmp_path / "o.json"), *argv])
    assert fg.main() == 0
    return got


def test_single_day_uses_the_delay(monkeypatch, tmp_path):
    want = (date.today() - timedelta(days=fg.DEFAULT_DELAY)).isoformat()
    assert _run(monkeypatch, tmp_path, "--single-day") == {"start": want, "end": want}


def test_single_day_with_end_date(monkeypatch, tmp_path):
    assert _run(monkeypatch, tmp_path, "--single-day", "--end-date", "2026-12-01") == {
        "start": "2026-12-01", "end": "2026-12-01"}


def test_days_is_unchanged(monkeypatch, tmp_path):
    assert _run(monkeypatch, tmp_path, "--days", "7") == {"start": None, "end": None}


def test_single_day_and_start_date_conflict(monkeypatch, tmp_path):
    with pytest.raises(SystemExit):
        _run(monkeypatch, tmp_path, "--single-day", "--start-date", "2026-12-01")
