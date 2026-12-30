"""scripts/backfill_analytics_history.py unit tests (#2821 wave2 followup)."""
from __future__ import annotations

import argparse
import json
import pathlib
from datetime import date

import pytest

import scripts.backfill_analytics_history as backfill
from scripts.append_analytics_history import (
    GA4_PAGES_FILE,
    GA4_TOTALS_FILE,
    GSC_BY_PAGE_FILE,
    GSC_BY_QUERY_FILE,
    GSC_TOTALS_FILE,
    GSC_WP_TOTALS_FILE,
)


def _read_jsonl(path: pathlib.Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def _args(**overrides) -> argparse.Namespace:
    base = dict(
        property_id="123", sa_json="{}", top_n=100, top_page=5000,
        site_url="https://navi.omcha.jp/", site_url_wp=None, client_id="cid",
        client_secret="csecret", refresh_token="rtoken",
        sleep_seconds=0,
    )
    base.update(overrides)
    return argparse.Namespace(**base)


def _fake_ga4(property_id, sa_json, days, top_n, end_date=None, inclusive_days=False):
    assert days == 1 and inclusive_days, "1 日窓で取る"
    return {
        "range": {"start": end_date, "end": end_date, "days": days},
        "totals": {"rows_by_page": 1, "screenPageViews_sum": 10, "engagedSessions_sum": 4},
        "by_page": [{"hostName": "navi.omcha.jp", "pagePath": "/x/",
                     "screenPageViews": 10, "engagedSessions": 4,
                     "averageSessionDuration": 1.0, "bounceRate": 0.5}],
    }


def _fake_gsc(site_url, client_id, client_secret, refresh_token, days, delay, end_date=None,
              start_date=None, top_page=100):
    assert start_date == end_date, "1 日窓で取る (navi-brain#301)"
    return {
        "range": {"start": end_date, "end": end_date, "days": days, "delay_days": delay},
        "totals": {"queries": 1, "pages": 1, "clicks_sum": 2, "impressions_sum": 20},
        "by_query": [{"query": "q", "clicks": 2, "impressions": 20, "ctr": 0.1, "position": 3.0}],
        "by_page": [{"page": "/x/", "clicks": 2, "impressions": 20, "ctr": 0.1, "position": 3.0}],
        "by_combo": [],
    }


def test_date_range_inclusive():
    days = list(backfill._date_range(date(2026, 6, 24), date(2026, 6, 26)))
    assert days == [date(2026, 6, 24), date(2026, 6, 25), date(2026, 6, 26)]


def test_run_backfills_each_day(tmp_path, monkeypatch):
    monkeypatch.setattr(backfill, "fetch_ga4", _fake_ga4)
    monkeypatch.setattr(backfill, "fetch_gsc", _fake_gsc)

    total = backfill.run(date(2026, 6, 24), date(2026, 6, 25), tmp_path, _args())

    ga4_totals = _read_jsonl(tmp_path / GA4_TOTALS_FILE)
    gsc_totals = _read_jsonl(tmp_path / GSC_TOTALS_FILE)
    assert {r["date"] for r in ga4_totals} == {"2026-06-24", "2026-06-25"}
    assert {r["date"] for r in gsc_totals} == {"2026-06-24", "2026-06-25"}
    assert total > 0


def test_run_idempotent_on_rerun(tmp_path, monkeypatch):
    monkeypatch.setattr(backfill, "fetch_ga4", _fake_ga4)
    monkeypatch.setattr(backfill, "fetch_gsc", _fake_gsc)

    backfill.run(date(2026, 6, 24), date(2026, 6, 25), tmp_path, _args())
    second_total = backfill.run(date(2026, 6, 24), date(2026, 6, 25), tmp_path, _args())

    assert second_total == 0
    ga4_totals = _read_jsonl(tmp_path / GA4_TOTALS_FILE)
    assert len(ga4_totals) == 2  # 再実行で重複していない


def test_run_skips_ga4_without_credentials(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(backfill, "fetch_ga4", lambda *a, **k: calls.append("ga4") or _fake_ga4(*a, **k))
    monkeypatch.setattr(backfill, "fetch_gsc", _fake_gsc)

    backfill.run(date(2026, 6, 24), date(2026, 6, 24), tmp_path,
                 _args(property_id=None, sa_json=None))

    assert calls == []
    assert not (tmp_path / GA4_TOTALS_FILE).exists()
    assert (tmp_path / GSC_TOTALS_FILE).exists()


def test_run_continues_after_one_day_failure(tmp_path, monkeypatch):
    def flaky_ga4(property_id, sa_json, days, top_n, end_date=None, inclusive_days=False):
        if end_date == "2026-06-24":
            raise RuntimeError("simulated API failure")
        return _fake_ga4(property_id, sa_json, days, top_n, end_date, inclusive_days)

    monkeypatch.setattr(backfill, "fetch_ga4", flaky_ga4)
    monkeypatch.setattr(backfill, "fetch_gsc", _fake_gsc)

    backfill.run(date(2026, 6, 24), date(2026, 6, 25), tmp_path, _args())

    ga4_totals = _read_jsonl(tmp_path / GA4_TOTALS_FILE)
    assert {r["date"] for r in ga4_totals} == {"2026-06-25"}  # 24日だけ欠けて25日は成功


def test_run_backfills_wp_lane_into_separate_files(tmp_path, monkeypatch):
    """--site-url-wp を渡すと WP レーンが gsc_wp_*.jsonl に別途 backfill される。"""
    seen_site_urls = []

    def recording_gsc(site_url, *a, **kw):
        seen_site_urls.append(site_url)
        return _fake_gsc(site_url, *a, **kw)

    monkeypatch.setattr(backfill, "fetch_ga4", _fake_ga4)
    monkeypatch.setattr(backfill, "fetch_gsc", recording_gsc)

    backfill.run(date(2026, 6, 24), date(2026, 6, 24), tmp_path,
                 _args(site_url_wp="https://omcha.jp/"))

    assert seen_site_urls == ["https://navi.omcha.jp/", "https://omcha.jp/"]
    assert {r["date"] for r in _read_jsonl(tmp_path / GSC_TOTALS_FILE)} == {"2026-06-24"}
    assert {r["date"] for r in _read_jsonl(tmp_path / GSC_WP_TOTALS_FILE)} == {"2026-06-24"}


def test_run_skips_wp_lane_when_site_url_wp_absent(tmp_path, monkeypatch):
    monkeypatch.setattr(backfill, "fetch_ga4", _fake_ga4)
    monkeypatch.setattr(backfill, "fetch_gsc", _fake_gsc)

    backfill.run(date(2026, 6, 24), date(2026, 6, 24), tmp_path, _args())

    assert (tmp_path / GSC_TOTALS_FILE).exists()
    assert not (tmp_path / GSC_WP_TOTALS_FILE).exists()


def test_main_rejects_start_after_end(monkeypatch, capsys):
    monkeypatch.setattr(
        "sys.argv",
        ["backfill_analytics_history.py", "--start-date", "2026-07-02", "--end-date", "2026-07-01"],
    )
    assert backfill.main() == 2


def _old_history(tmp_path):
    for name, key in ((GSC_BY_PAGE_FILE, "page"), (GSC_BY_QUERY_FILE, "query"), (GSC_TOTALS_FILE, "x")):
        (tmp_path / name).write_text("".join(
            json.dumps({"date": d, key: "old", "impressions": 40}) + "\n"
            for d in ("2026-06-23", "2026-06-24", "2026-06-26")), encoding="utf-8")


def test_replace_gsc_swaps_only_the_given_days(tmp_path, monkeypatch):
    monkeypatch.setattr(backfill, "fetch_gsc", _fake_gsc)
    _old_history(tmp_path)
    # 24 は置き換え、25 は無かった日を足す、23 と 26 はそのまま。日付順に並ぶ
    backfill.replace_gsc(date(2026, 6, 24), date(2026, 6, 25), tmp_path, _args())
    for name in (GSC_BY_PAGE_FILE, GSC_BY_QUERY_FILE):
        assert [(r["date"], r["impressions"]) for r in _read_jsonl(tmp_path / name)] == [
            ("2026-06-23", 40), ("2026-06-24", 20), ("2026-06-25", 20), ("2026-06-26", 40)]
    assert [r["date"] for r in _read_jsonl(tmp_path / GSC_TOTALS_FILE)] == [
        "2026-06-23", "2026-06-24", "2026-06-25", "2026-06-26"]
    seen = json.loads((tmp_path / "seen_dates.json").read_text(encoding="utf-8"))
    assert seen["gsc"] == {"2026-06-24": True, "2026-06-25": True}


@pytest.mark.parametrize("bad", ["raise", "empty"])
def test_replace_gsc_writes_nothing_when_one_day_fails(tmp_path, monkeypatch, bad):
    def flaky(*a, end_date=None, **kw):
        if end_date == "2026-06-25":
            if bad == "raise":
                raise RuntimeError("simulated")
            return {**_fake_gsc(*a, end_date=end_date, **kw), "by_page": []}
        return _fake_gsc(*a, end_date=end_date, **kw)

    monkeypatch.setattr(backfill, "fetch_gsc", flaky)
    _old_history(tmp_path)
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    with pytest.raises(RuntimeError):
        backfill.replace_gsc(date(2026, 6, 24), date(2026, 6, 25), tmp_path, _args())
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before
