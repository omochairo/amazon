"""format_ga4_report の「特集ページ・診断（月ごと）」の集計と表示 (navi-brain#166 F18)。"""
from __future__ import annotations

from scripts.format_ga4_report import render, summarize_feature_events


def test_summarize_feature_events_groups_and_normalizes_pages():
    rows = [
        {"yearMonth": "202611", "eventName": "diagnosis_start", "pagePath": "/diagnosis/index.html", "eventCount": 4},
        {"yearMonth": "202611", "eventName": "diagnosis_complete", "pagePath": "/diagnosis/", "eventCount": 2},
        {"yearMonth": "202611", "eventName": "diagnosis_start", "pagePath": "/other/", "eventCount": 99},
        {"yearMonth": "202610", "eventName": "affiliate_click", "pagePath": "/ranking/index.html", "eventCount": 3},
        {"yearMonth": "202610", "eventName": "affiliate_click", "pagePath": "/ranking", "eventCount": 2},
        {"yearMonth": "202610", "eventName": "affiliate_click", "pagePath": "/products/x/", "eventCount": 50},
    ]
    result = summarize_feature_events(rows)
    assert [month["yearMonth"] for month in result] == ["202610", "202611"]
    assert result[0]["affiliate"]["/ranking/"] == 5
    assert result[0]["affiliate_total"] == 5
    assert result[1]["diagnosis_start"] == 4
    assert result[1]["diagnosis_complete"] == 2


def test_render_feature_events_includes_tables_and_zero_start_rate():
    report = render({"feature_events": {"range": {"start": "2026-10-01", "end": "2026-11-14"}, "rows": [
        {"yearMonth": "202611", "eventName": "diagnosis_complete", "pagePath": "/diagnosis/", "eventCount": 1},
        {"yearMonth": "202611", "eventName": "affiliate_click", "pagePath": "/price/", "eventCount": 2},
    ]}}, 20, 10)
    assert "## 特集ページ・診断（月ごと）" in report
    assert "対象期間: 2026-10-01 〜 2026-11-14" in report
    assert "| 2026-11 | 0 | 1 | — | 0 | 0 | 0 |" in report
    assert "| 月 | 診断 | ランキング | 予算別 | おトク | 値下げ | クリスマス | 誕生日 | 家族ゲーム | 室内遊具 | マグネット | ドリームスイッチ比較 | ことばずかん比較 | 合計 |" in report
    assert "| 2026-11 | 0 | 0 | 0 | 0 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 2 |" in report
    assert "今月は途中まで。" in report


def test_render_empty_feature_events_and_legacy_without_section():
    empty = render({"feature_events": {"range": {}, "rows": []}}, 20, 10)
    assert "## 特集ページ・診断（月ごと）" in empty
    assert "（データなし）" in empty
    legacy = render({}, 20, 10)
    assert "## 特集ページ・診断（月ごと）" not in legacy


def test_summarize_normalizes_query_and_counts_every_feature_page():
    rows = [
        {"yearMonth": "202611", "eventName": "affiliate_click", "pagePath": p, "eventCount": 1}
        for p in ["/diagnosis/?w=child", "/ranking", "/cospa/index.html", "/deals/", "/price", "/magnet-blocks/"]
    ] + [
        {"yearMonth": "202611", "eventName": "diagnosis_pick_click", "pagePath": "/diagnosis", "eventCount": 3},
        {"yearMonth": "202611", "eventName": "diagnosis_share", "pagePath": "/diagnosis/index.html", "eventCount": 2},
        {"yearMonth": "202611", "eventName": "affiliate_click", "pagePath": "/price/b0xxxx/", "eventCount": 9},
    ]
    month = summarize_feature_events(rows)[0]
    assert month["affiliate"] == {"/diagnosis/": 1, "/ranking/": 1, "/cospa/": 1, "/deals/": 1, "/price/": 1,
                                  "/xmas-age-*/": 0, "/birthday-age-*/": 0, "/family-games/": 0,
                                  "/indoor-play/": 0, "/magnet-blocks/": 1, "/dreamswitch-hikaku/": 0,
                                  "/kotobazukan-hikaku/": 0}
    assert month["affiliate_total"] == 6, "特集ページの配下 (/price/<asin>/) は数えない"
    assert month["diagnosis_pick_click"] == 3
    assert month["diagnosis_share"] == 2


def test_render_completion_rate_and_broken_feature_payload():
    report = render({"feature_events": {"range": {"start": "2026-10-01", "end": "2026-11-12"}, "rows": [
        {"yearMonth": "202610", "eventName": "diagnosis_start", "pagePath": "/diagnosis/", "eventCount": 8},
        {"yearMonth": "202610", "eventName": "diagnosis_complete", "pagePath": "/diagnosis/", "eventCount": 6},
    ]}}, 20, 10)
    assert "| 2026-10 | 8 | 6 | 75.0% | 0 | 0 | 0 |" in report
    broken = render({"feature_events": {"range": None, "rows": None}}, 20, 10)
    assert "（データなし）" in broken
    no_month = render({"feature_events": {"range": {}, "rows": [{"yearMonth": "", "eventName": "diagnosis_start", "pagePath": "/diagnosis/", "eventCount": 1}]}}, 20, 10)
    assert "（データなし）" in no_month


def test_xmas_pages_are_summed_into_one_column():
    """navi-brain#166 F10: /xmas-age-N/ の 7 ページは「クリスマス」の 1 列にまとめる。"""
    rows = [
        {"yearMonth": "202612", "eventName": "affiliate_click", "pagePath": p, "eventCount": n}
        for p, n in [("/xmas-age-0/", 2), ("/xmas-age-6", 3), ("/xmas-age-3/index.html", 1),
                     ("/xmas-age-x/", 50), ("/xmas-age-3/foo/", 50)]
    ]
    month = summarize_feature_events(rows)[0]
    assert month["affiliate"]["/xmas-age-*/"] == 6
    assert month["affiliate_total"] == 6
    report = render({"feature_events": {"range": {"start": "2026-11-01", "end": "2026-12-20"}, "rows": rows}}, 20, 10)
    assert "| 2026-12 | 0 | 0 | 0 | 0 | 0 | 6 | 0 | 0 | 0 | 0 | 0 | 0 | 6 |" in report


def test_birthday_pages_are_summed_into_one_column():
    """誕生日 × 年齢のページ (/birthday-age-N/) は「誕生日」の 1 列にまとめる。"""
    rows = [
        {"yearMonth": "202612", "eventName": "affiliate_click", "pagePath": p, "eventCount": n}
        for p, n in [("/birthday-age-1/", 2), ("/birthday-age-6", 3), ("/birthday-age-x/", 50)]
    ]
    month = summarize_feature_events(rows)[0]
    assert month["affiliate"]["/birthday-age-*/"] == 5
    assert month["affiliate_total"] == 5


def test_render_total_uses_site_total_not_top_page_sum():
    report = render({"totals": {"screenPageViews_sum": 1500, "engagedSessions_sum": 700,
                                "screenPageViews_sitewide": 2000, "engagedSessions_sitewide": 900}}, 20, 10)
    assert "- 合計 PV: **2,000**" in report
    assert "- 合計 engagedSessions: **900**" in report
    assert "1,500" not in report


def test_render_without_site_total_does_not_call_the_sum_a_total():
    report = render({"totals": {"screenPageViews_sum": 1500, "engagedSessions_sum": 700}}, 20, 10)
    assert "- 合計 PV" not in report
    assert "- 上位ページの PV の計（全体の合計ではない）: **1,500**" in report
