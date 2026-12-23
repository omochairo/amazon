"""navi-brain#281: 検出器は navi の日本だけの行があればそちらを使う。"""
import detect_engagement_drop as drop
import detect_orphan_pages as orphan
import format_ga4_report as report

HOST = "navi.omcha.jp"


def _row(path, pv):
    return {"hostName": HOST, "pagePath": path, "screenPageViews": pv, "engagedSessions": 1,
            "engagementRate": 0.01, "averageSessionDuration": 0.2, "bounceRate": 0.99,
            "entrances": pv}


def test_detectors_prefer_japan_rows():
    data = {"by_page": [_row("/products/bot/", 500)],
            "navi_japan": {"by_page": [_row("/products/jp/", 200)]}}
    for detect in (drop.detect, orphan.detect):
        assert [r["page_path"] for r in detect(data)["detected"]] == ["/products/jp/"]


def test_detectors_fall_back_without_japan_rows():
    data = {"by_page": [_row("/products/bot/", 500)]}
    for detect in (drop.detect, orphan.detect):
        assert [r["page_path"] for r in detect(data)["detected"]] == ["/products/bot/"]


def test_report_shows_all_and_japan():
    data = {"navi_japan": {"totals": {"all": {"screenPageViews": 300}, "jp": {"screenPageViews": 90}},
                           "by_page": [_row("/products/jp/", 90)]}}
    out = report.render(data, 10, 10)
    assert "| 全ての国 | 300 |" in out and "| 日本 | 90 |" in out and "/products/jp/" in out


def test_detectors_do_not_fall_back_when_japan_rows_are_empty():
    data = {"by_page": [_row("/products/bot/", 500)], "navi_japan": {"by_page": []}}
    for detect in (drop.detect, orphan.detect):
        assert detect(data)["detected"] == []
