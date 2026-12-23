"""scripts/fetch_ga4_affiliate_clicks.py の単体テスト (navi-brain#165 T6)。

GA4 API は呼ばない。client はリクエストを記録して用意した応答を返す偽物にし、
応答は google-analytics-data の本物の型で組み立てる。数字はすべて架空。
"""
from __future__ import annotations

import json
from datetime import date, datetime, timezone

import pytest
from google.analytics.data_v1beta.types import (
    DimensionValue, MetricValue, ResponseMetaData, Row, RunReportResponse, SamplingMetadata,
)

from scripts import fetch_ga4_affiliate_clicks as m


def _resp(rows, row_count=None, **meta):
    return RunReportResponse(
        rows=[Row(dimension_values=[DimensionValue(value=v) for v in dims],
                  metric_values=[MetricValue(value=str(n))]) for dims, n in rows],
        row_count=len(rows) if row_count is None else row_count,
        metadata=ResponseMetaData(**meta),
    )


class FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def run_report(self, req):
        self.requests.append(req)
        # 用意した応答が尽きたら空の応答 (後から足したクエリが既存のテストの応答を食わないように)
        return self.responses.pop(0) if self.responses else _resp([])


# ---------------------------------------------------------------- 日付の窓

def test_today_jst_crosses_utc_midnight():
    # UTC 11-13 15:30 は日本時間 11-14 00:30
    assert m.today_jst(datetime(2026, 11, 13, 15, 30, tzinfo=timezone.utc)) == date(2026, 11, 14)
    assert m.today_jst(datetime(2026, 11, 13, 14, 59, tzinfo=timezone.utc)) == date(2026, 11, 13)


def test_default_window_drops_today_and_yesterday_and_is_inclusive():
    start, end = m.resolve_window(start=None, end=None, days=28, today=date(2026, 11, 15))
    assert end == date(2026, 11, 13)
    assert start == date(2026, 10, 17)
    assert (end - start).days + 1 == 28


def test_window_56_days_for_trend():
    start, end = m.resolve_window(start=None, end=None, days=56, today=date(2026, 11, 15))
    assert (end - start).days + 1 == 56


def test_explicit_start_end_win():
    start, end = m.resolve_window(start="2026-11-01", end="2026-11-07", days=28,
                                  today=date(2026, 11, 15))
    assert (start, end) == (date(2026, 11, 1), date(2026, 11, 7))


def test_end_only_counts_days_back():
    start, end = m.resolve_window(start=None, end="2026-11-07", days=7, today=date(2026, 11, 15))
    assert (start, end) == (date(2026, 11, 1), date(2026, 11, 7))


def test_reversed_window_is_rejected():
    with pytest.raises(ValueError):
        m.resolve_window(start="2026-11-08", end="2026-11-07", days=7, today=date(2026, 11, 15))
    with pytest.raises(ValueError):
        m.resolve_window(start=None, end=None, days=0, today=date(2026, 11, 15))


# ---------------------------------------------------------------- 行の整形

def test_parse_ga4_date():
    assert m.parse_ga4_date("20261105") == "2026-11-05"
    assert m.parse_ga4_date("(other)") == "(other)"


def test_rows_from_response_click_shape_keeps_not_set():
    res = _resp([(["20261105", "/products/b0bsh34yr8/", "buy-top", "amazon", "B0BSH34YR8"], 3),
                 (["20261105", "/ranking/", "(not set)", "rakuten", "(not set)"], 1)])
    rows = m.rows_from_response(res, m.CLICK_DIMS, m.CLICK_KEYS)
    assert rows[0] == {"date": "2026-11-05", "pagePath": "/products/b0bsh34yr8/",
                       "slot": "buy-top", "network": "amazon", "asin": "B0BSH34YR8",
                       "eventCount": 3}
    assert rows[1]["slot"] == "(not set)" and rows[1]["asin"] == "(not set)"


def test_rows_from_response_event_shape():
    res = _resp([(["20261105", "/", "page_view"], 12)])
    assert m.rows_from_response(res, m.EVENT_DIMS, m.EVENT_KEYS) == [
        {"date": "2026-11-05", "pagePath": "/", "eventName": "page_view", "eventCount": 12}]


def test_metadata_warnings():
    assert m.metadata_warnings(_resp([])) == []
    res = _resp([], subject_to_thresholding=True, data_loss_from_other_row=True,
                sampling_metadatas=[SamplingMetadata(samples_read_count=517, sampling_space_size=983)])
    warns = m.metadata_warnings(res)
    assert len(warns) == 3
    assert any("しきい値" in w for w in warns)
    assert any("サンプリング" in w for w in warns)
    assert any("(other)" in w for w in warns)
    # ログに出るので数値を入れない
    assert not any(("517" in w) or ("983" in w) for w in warns)


# ---------------------------------------------------------------- リクエスト

def _filter_fields(expr):
    """and_group の中の (field, 値) を取り出す。"""
    out = []
    for e in expr.and_group.expressions:
        f = e.filter
        if f.in_list_filter.values:
            out.append((f.field_name, tuple(f.in_list_filter.values)))
        else:
            out.append((f.field_name, f.string_filter.value,
                        f.string_filter.match_type.name))
    return out


def test_click_request_dims_filter_and_order():
    req = m.build_request("123", date(2026, 11, 1), date(2026, 11, 28), m.CLICK_DIMS,
                          m.click_filter(), offset=10000, limit=10000)
    assert req.property == "properties/123"
    assert [d.name for d in req.dimensions] == [
        "date", "pagePath", "customEvent:slot", "customEvent:network", "customEvent:asin"]
    assert [x.name for x in req.metrics] == ["eventCount"]
    assert (req.date_ranges[0].start_date, req.date_ranges[0].end_date) == ("2026-11-01", "2026-11-28")
    assert _filter_fields(req.dimension_filter) == [
        ("hostName", "navi.omcha.jp", "EXACT"), ("countryId", "JP", "EXACT"), ("eventName", "affiliate_click", "EXACT")]
    assert [o.dimension.dimension_name for o in req.order_bys] == m.CLICK_DIMS
    assert (req.offset, req.limit) == (10000, 10000)


def test_event_request_filters_by_event_names():
    req = m.build_request("123", date(2026, 11, 1), date(2026, 11, 28), m.EVENT_DIMS,
                          m.event_filter())
    fields = _filter_fields(req.dimension_filter)
    assert fields[0] == ("hostName", "navi.omcha.jp", "EXACT")
    assert fields[1] == ("countryId", "JP", "EXACT")
    assert fields[2][0] == "eventName"
    names = set(fields[2][1])
    assert {"page_view", "affiliate_click", "m_sticky_tap", "sale_notice_click",
            "diagnosis_start", "diagnosis_complete", "article_feedback"} <= names


def test_nav_request_dims_filter_and_order():
    req = m.build_request("123", date(2026, 11, 1), date(2026, 11, 28), m.NAV_DIMS,
                          m.nav_filter())
    # 登録済みのカスタムディメンションは slot だけ (未登録を指定すると全体が 400)
    assert [d.name for d in req.dimensions] == [
        "date", "pagePath", "eventName", "customEvent:slot"]
    assert [x.name for x in req.metrics] == ["eventCount"]
    assert _filter_fields(req.dimension_filter) == [
        ("hostName", "navi.omcha.jp", "EXACT"),
        ("countryId", "JP", "EXACT"),
        ("eventName", ("nav_click", "home_section_view", "video_play"))]
    assert [o.dimension.dimension_name for o in req.order_bys] == m.NAV_DIMS


def test_nav_rows_have_slot_and_event_name():
    res = _resp([(["20261126", "/", "nav_click", "hero:diagnosis"], 3)])
    assert m.rows_from_response(res, m.NAV_DIMS, m.NAV_KEYS) == [
        {"date": "2026-11-26", "pagePath": "/", "eventName": "nav_click",
         "slot": "hero:diagnosis", "eventCount": 3}]


def test_nav_event_names_exist_in_site_js():
    import pathlib
    base = pathlib.Path(__file__).resolve().parents[2] / "hugo/assets/js"
    js = "".join((base / n).read_text(encoding="utf-8") for n in ("nav_click.js", "yt_inline.js"))
    for name in m.NAV_EVENTS:
        assert f"'{name}'" in js, name


def test_event_names_exist_in_site_js():
    """EVENT_NAMES は実際に hugo/assets/js/ が送っている名前 (page_view は GA4 の自動送信)。"""
    import pathlib
    js = "".join(p.read_text(encoding="utf-8")
                 for p in (pathlib.Path(__file__).resolve().parents[2] / "hugo/assets/js").glob("*.js"))
    for name in m.EVENT_NAMES:
        if name == "page_view":
            continue
        assert f'"{name}"' in js or f"'{name}'" in js, name


# ---------------------------------------------------------------- ページ送り

def test_run_paged_follows_offset_until_row_count():
    page1 = _resp([(["20261105", f"/p{i}/", "page_view"], 1) for i in range(3)], row_count=7)
    page2 = _resp([(["20261105", f"/q{i}/", "page_view"], 1) for i in range(3)], row_count=7,
                  subject_to_thresholding=True)
    page3 = _resp([(["20261105", "/r/", "page_view"], 1)], row_count=7,
                  subject_to_thresholding=True)
    client = FakeClient([page1, page2, page3])
    rows, warns = m.run_paged(client, "1", date(2026, 11, 1), date(2026, 11, 7), m.EVENT_DIMS,
                              m.EVENT_KEYS, m.event_filter(), page_size=3)
    assert len(rows) == 7
    assert [r.offset for r in client.requests] == [0, 3, 6]
    assert all(r.limit == 3 for r in client.requests)
    assert len(warns) == 1  # 同じ警告は 1 回だけ


def test_run_paged_single_page_and_empty():
    client = FakeClient([_resp([])])
    rows, warns = m.run_paged(client, "1", date(2026, 11, 1), date(2026, 11, 7), m.EVENT_DIMS,
                              m.EVENT_KEYS, m.event_filter())
    assert rows == [] and warns == [] and len(client.requests) == 1


def test_run_paged_stops_when_page_is_empty_even_if_row_count_says_more():
    client = FakeClient([_resp([(["20261105", "/", "page_view"], 1)], row_count=5), _resp([], row_count=5)])
    rows, _ = m.run_paged(client, "1", date(2026, 11, 1), date(2026, 11, 7), m.EVENT_DIMS,
                          m.EVENT_KEYS, m.event_filter(), page_size=1)
    assert len(rows) == 1 and len(client.requests) == 2


def test_fetch_combines_both_queries():
    clicks = _resp([(["20261105", "/products/b0bsh34yr8/", "buy-top", "amazon", "B0BSH34YR8"], 2)])
    events = _resp([(["20261105", "/products/b0bsh34yr8/", "page_view"], 9)],
                   subject_to_thresholding=True)
    client = FakeClient([clicks, events, _resp([]), _resp([])])
    out = m.fetch(client, "1", date(2026, 11, 1), date(2026, 11, 7))
    assert out["meta"]["range"] == {"start": "2026-11-01", "end": "2026-11-07"}
    assert out["meta"]["host"] == "navi.omcha.jp"
    assert out["clicks"][0]["slot"] == "buy-top"
    assert out["events"][0]["eventName"] == "page_view"
    assert len(out["meta"]["warnings"]) == 1 and out["meta"]["warnings"][0].startswith("イベントの取得")


def test_fetch_includes_nav_rows():
    clicks = _resp([(["20261105", "/", "hero:x", "amazon", "B0BSH34YR8"], 1)])
    events = _resp([(["20261105", "/", "page_view"], 9)])
    nav = _resp([(["20261126", "/", "home_section_view", "sec:latest"], 4)])
    client = FakeClient([clicks, events, nav, _resp([])])
    out = m.fetch(client, "1", date(2026, 11, 1), date(2026, 11, 7))
    assert out["nav"] == [{"date": "2026-11-26", "pagePath": "/", "eventName": "home_section_view",
                           "slot": "sec:latest", "eventCount": 4}]
    # クリック・イベント・サイト内の移動・記事のセクション・クリスマスページ経由・全ての国・ゲームの入り口
    assert len(client.requests) == 7
    assert [d.name for d in client.requests[2].dimensions][-1] == "customEvent:slot"


def test_fetch_keeps_main_rows_when_nav_query_fails():
    class _Boom(FakeClient):
        def run_report(self, req):
            if len(self.requests) == 2:
                self.requests.append(req)
                raise RuntimeError("400 bad dimension")
            return super().run_report(req)

    clicks = _resp([(["20261105", "/p/", "buy-top", "amazon", "B0BSH34YR8"], 2)])
    events = _resp([(["20261105", "/p/", "page_view"], 9)])
    out = m.fetch(_Boom([clicks, events]), "1", date(2026, 11, 1), date(2026, 11, 7))
    assert len(out["clicks"]) == 1 and len(out["events"]) == 1
    assert out["nav"] == []
    assert any(w.startswith("サイト内の移動の取得") and "RuntimeError" in w
               for w in out["meta"]["warnings"])
    # 例外の本文 (API のエラー文) は warning に入れない
    assert not any("bad dimension" in w for w in out["meta"]["warnings"])



# ---------------------------------------------------------------- 記事のセクション (navi-brain#165 R0)

def test_article_request_dims_filter_and_order():
    req = m.build_request("123", date(2026, 12, 1), date(2026, 12, 28), m.ARTICLE_DIMS,
                          m.article_filter())
    # 記事ごとには見ないので pagePath を取らない。カスタムディメンションは登録済みの slot だけ
    assert [d.name for d in req.dimensions] == ["date", "eventName", "customEvent:slot"]
    assert _filter_fields(req.dimension_filter) == [
        ("hostName", "navi.omcha.jp", "EXACT"),
        ("countryId", "JP", "EXACT"),
        ("eventName", ("article_section_view", "article_click_section"))]
    assert [o.dimension.dimension_name for o in req.order_bys] == m.ARTICLE_DIMS


def test_article_event_names_exist_in_site_js():
    import pathlib
    js = (pathlib.Path(__file__).resolve().parents[2] / "hugo/assets/js/article_section.js"
          ).read_text(encoding="utf-8")
    for name in m.ARTICLE_EVENTS:
        assert f"'{name}'" in js, name


def test_fetch_includes_article_rows():
    art = _resp([(["20261212", "article_click_section", "h2:03|buy-top"], 2)])
    client = FakeClient([_resp([]), _resp([]), _resp([]), art])
    out = m.fetch(client, "1", date(2026, 12, 1), date(2026, 12, 14))
    assert out["article"] == [{"date": "2026-12-12", "eventName": "article_click_section",
                               "slot": "h2:03|buy-top", "eventCount": 2}]
    assert out["meta"]["warnings"] == []


def test_fetch_keeps_other_rows_when_article_query_fails():
    class _Boom(FakeClient):
        def run_report(self, req):
            if len(self.requests) == 3:
                self.requests.append(req)
                raise RuntimeError("400 bad dimension")
            return super().run_report(req)

    clicks = _resp([(["20261105", "/p/", "buy-top", "amazon", "B0BSH34YR8"], 2)])
    nav = _resp([(["20261126", "/", "nav_click", "menu:home"], 1)])
    out = m.fetch(_Boom([clicks, _resp([]), nav]), "1", date(2026, 11, 1), date(2026, 11, 7))
    assert len(out["clicks"]) == 1 and len(out["nav"]) == 1 and out["article"] == []
    assert any(w.startswith("記事のセクションの取得") and "RuntimeError" in w
               for w in out["meta"]["warnings"])
    assert not any("bad dimension" in w for w in out["meta"]["warnings"])


# ---------------------------------------------------------------- クリスマスページ経由 (navi-brain#169 対策 5)

def test_xmas_ref_request_dims_and_filter():
    req = m.build_request("123", date(2026, 12, 1), date(2026, 12, 14), m.XMAS_REF_DIMS,
                          m.xmas_ref_filter())
    assert [d.name for d in req.dimensions] == ["date", "pagePath", "pageReferrer"]
    assert _filter_fields(req.dimension_filter) == [
        ("hostName", "navi.omcha.jp", "EXACT"),
        ("countryId", "JP", "EXACT"),
        ("eventName", "affiliate_click", "EXACT"),
        ("pageReferrer", "https://navi.omcha.jp/xmas-", "BEGINS_WITH")]


def test_referrer_path_keeps_only_navi_xmas_and_drops_query():
    assert m.referrer_path("https://navi.omcha.jp/xmas-age-3/") == "/xmas-age-3/"
    assert m.referrer_path("https://navi.omcha.jp/xmas-age-5-boy/?utm_source=x#top") == "/xmas-age-5-boy/"
    assert m.referrer_path("https://www.google.com/search?q=xmas") is None
    assert m.referrer_path("https://navi.omcha.jp/products/b0bsh34yr8/") is None
    assert m.referrer_path("") is None


def test_xmas_ref_rows_mark_and_merge():
    rows = [
        {"date": "2026-12-10", "pagePath": "/products/b0a/", "referrer": "https://navi.omcha.jp/xmas-age-3/", "eventCount": 2},
        {"date": "2026-12-10", "pagePath": "/products/b0a/", "referrer": "https://navi.omcha.jp/xmas-age-3/?x=1", "eventCount": 1},
        {"date": "2026-12-10", "pagePath": "/products/b0a/", "referrer": "https://example.com/xmas-age-3/", "eventCount": 9},
    ]
    assert m.xmas_ref_rows(rows) == [{"date": "2026-12-10", "pagePath": "/products/b0a/",
                                      "referrer": "/xmas-age-3/", "eventName": m.XMAS_REF_EVENT,
                                      "eventCount": 3}]


def test_fetch_includes_xmas_ref_rows_and_survives_failure():
    ref = _resp([(["20261210", "/products/b0a/", "https://navi.omcha.jp/xmas-age-3/"], 2)])
    client = FakeClient([_resp([]), _resp([]), _resp([]), _resp([]), ref])
    out = m.fetch(client, "1", date(2026, 12, 1), date(2026, 12, 14))
    assert out["xmas_ref"] == [{"date": "2026-12-10", "pagePath": "/products/b0a/",
                                "referrer": "/xmas-age-3/", "eventName": m.XMAS_REF_EVENT,
                                "eventCount": 2}]
    assert out["meta"]["warnings"] == []

    class _Boom(FakeClient):
        def run_report(self, req):
            if len(self.requests) == 4:
                self.requests.append(req)
                raise RuntimeError("400 bad dimension")
            return super().run_report(req)

    clicks = _resp([(["20261105", "/p/", "buy-top", "amazon", "B0BSH34YR8"], 2)])
    out = m.fetch(_Boom([clicks]), "1", date(2026, 12, 1), date(2026, 12, 14))
    assert len(out["clicks"]) == 1 and out["xmas_ref"] == []
    assert any(w.startswith("クリスマスページ経由の取得") for w in out["meta"]["warnings"])
    assert not any("bad dimension" in w for w in out["meta"]["warnings"])


# ---------------------------------------------------------------- main

def test_main_writes_jsonl_and_meta(tmp_path, monkeypatch, capsys):
    out = {"meta": {"range": {"start": "2026-11-01", "end": "2026-11-07"}, "warnings": ["W"],
                    "host": "navi.omcha.jp", "fetched_at": "x"},
           "clicks": [{"date": "2026-11-05", "pagePath": "/", "slot": "sticky",
                       "network": "amazon", "asin": "", "eventCount": 1}],
           "events": [{"date": "2026-11-05", "pagePath": "/", "eventName": "page_view",
                       "eventCount": 4}],
           "nav": [{"date": "2026-11-26", "pagePath": "/", "eventName": "nav_click",
                    "slot": "menu:home", "eventCount": 2}],
           "article": [{"date": "2026-12-12", "eventName": "article_section_view",
                        "slot": "h2:01", "eventCount": 5}]}
    monkeypatch.setattr(m, "fetch", lambda *a, **k: out)
    monkeypatch.setattr(m, "_load_credentials", lambda s: None)

    class _Client:
        def __init__(self, credentials=None):
            pass

    import google.analytics.data_v1beta as ga
    monkeypatch.setattr(ga, "BetaAnalyticsDataClient", _Client)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    rows_path, meta_path = tmp_path / "rows.jsonl", tmp_path / "meta.json"
    rc = m.main(["--property-id", "1", "--sa-json", "{}", "--start", "2026-11-01",
                 "--end", "2026-11-07", "--out", str(rows_path), "--meta-out", str(meta_path)])
    assert rc == 0
    raw = rows_path.read_bytes()
    assert b"\r\n" not in raw
    lines = [json.loads(x) for x in raw.decode("utf-8").splitlines()]
    assert len(lines) == 4 and lines[1]["eventName"] == "page_view"
    assert lines[2]["eventName"] == "nav_click" and lines[2]["slot"] == "menu:home"
    assert lines[3] == {"date": "2026-12-12", "eventName": "article_section_view",
                        "slot": "h2:01", "eventCount": 5}
    assert json.loads(meta_path.read_text(encoding="utf-8"))["warnings"] == ["W"]
    assert "::warning::W" in capsys.readouterr().out


def test_main_requires_credentials(tmp_path, monkeypatch):
    monkeypatch.delenv("GA4_SA_JSON", raising=False)
    monkeypatch.delenv("GA4_PROPERTY_ID", raising=False)
    assert m.main(["--out", str(tmp_path / "x.jsonl")]) == 2
    assert m.main(["--property-id", "1", "--out", str(tmp_path / "x.jsonl")]) == 2
    assert not (tmp_path / "x.jsonl").exists()


def test_main_fails_loudly_on_api_error(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("400 bad dimension")
    monkeypatch.setattr(m, "fetch", boom)
    monkeypatch.setattr(m, "_load_credentials", lambda s: None)
    import google.analytics.data_v1beta as ga
    monkeypatch.setattr(ga, "BetaAnalyticsDataClient", lambda credentials=None: object())
    rc = m.main(["--property-id", "1", "--sa-json", "{}", "--out", str(tmp_path / "x.jsonl")])
    assert rc == 1
    assert not (tmp_path / "x.jsonl").exists()


def test_every_table_query_is_japan_only():
    for flt in (m.click_filter(), m.event_filter(), m.nav_filter(), m.article_filter(),
                m.xmas_ref_filter()):
        assert "countryId" in str(flt) and '"JP"' in str(flt)
    assert "countryId" not in str(m.all_countries_filter())


def test_fetch_marks_all_country_rows():
    every = _resp([(["20261220", "/", "page_view"], 7)])
    client = FakeClient([_resp([]), _resp([]), _resp([]), _resp([]), _resp([]), every])
    res = m.fetch(client, "1", date(2026, 12, 14), date(2026, 12, 20))
    assert [r["eventName"] for r in res["all_countries"]] == ["all:page_view"]


def test_games_ref_rows_hide_external_urls():
    d = {"date": "2026-12-20", "pagePath": "/family-games/"}
    rows = [{**d, "referrer": "https://navi.omcha.jp/?x=1", "eventCount": 2},
            {**d, "referrer": "https://navi.omcha.jp/", "eventCount": 1},
            {**d, "referrer": "https://www.google.com/search?q=secret", "eventCount": 4},
            {**d, "referrer": "https://navi.omcha.jp.example.com/a/", "eventCount": 1},
            {**d, "referrer": "", "eventCount": 3}]
    out = m.games_ref_rows(rows)
    assert {r["referrer"]: r["eventCount"] for r in out} == {"/": 3, "external": 5, "none": 3}
    assert all(r["eventName"] == m.GAMES_REF_EVENT for r in out)
    assert "JP" in str(m.games_ref_filter()) and "/family-games/" in str(m.games_ref_filter())


def test_fetch_includes_games_ref_and_survives_failure():
    ref = _resp([(["20261220", "/family-games/", "https://navi.omcha.jp/"], 2)])
    out = m.fetch(FakeClient([_resp([])] * 6 + [ref]), "1", date(2026, 12, 14), date(2026, 12, 20))
    assert [(r["referrer"], r["eventCount"]) for r in out["games_ref"]] == [("/", 2)]

    class _Boom(FakeClient):
        def run_report(self, req):
            if len(self.requests) == 6:
                self.requests.append(req)
                raise RuntimeError("boom")
            return super().run_report(req)

    out = m.fetch(_Boom([]), "1", date(2026, 12, 14), date(2026, 12, 20))
    assert out["games_ref"] == []
    assert any(w.startswith("家族で遊べるゲームの入り口") for w in out["meta"]["warnings"])
