"""先行セールを本文から読む・公式の題名を緩く読む (navi-brain#206 の残り)。

- 本番だけが自動登録されたときの「先行セールを足す確認」の issue に、出典の本文から読んだ
  先行セールの抜粋と YAML の候補を添える。本文を読むのは書く 1 件だけ (1 run 最大 1 回)
- 公式のフィードの題名に「開催」・曜日・「から」が無くても緩く読んで候補 (issue) にする。
  緩く読んだ期間は自動登録の関門 (official_periods / auto_eligible) に入れない
"""
from __future__ import annotations

import datetime as dt
import json
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import sale_announcements as sa  # noqa: E402
from scripts import sale_calendar_reminder as scr  # noqa: E402

D = dt.date
REAL_CALENDAR = scr.load_yaml(scr.CALENDAR)
AMAZON_OFFICIAL = next(f for f in sa.FEEDS if f["name"] == "PR TIMES（アマゾンジャパン）")
SOURCE = "https://prtimes.jp/main/html/rd/p/000009999.000004612.html"

# 2026-11-19 の実際の発表の書き方を写した本文 (文面は短く作り直したもの)
ARTICLE = """<html><head><script>var x = "先行セール 1月1日(金)から";</script></head><body>
<h1>Amazon、「Amazon ブラックフライデー」11月30日(月)0時から12月7日(月)23時59分までの8日間開催</h1>
<h2>先行セールを11月27日(金)から3日間開催</h2>
<p>また、先行セールも、11月27日(金)0時から11月29日(日)23時59分までの3日間開催します。</p>
<p>先行してお知らせしたキャンペーンは12月1日から実施します。</p>
</body></html>"""


def _event(event_id, name, start, end, source=SOURCE, auto="shop_sale_watch"):
    ev = {"id": event_id, "shop": "amazon", "name": name, "auto": auto,
          "phases": [{"start": start, "end": end}]}
    if source is not None:
        ev["source"] = source
    return ev


BF_AUTO = _event("black-friday-2026", "Amazon ブラックフライデー",
                 "2026-11-30T00:00:00+09:00", "2026-12-07T23:59:59+09:00")


# ---- 本文から先行セールを読む ----

def test_extract_presale_picks_the_most_complete_period():
    found = sa.extract_presale(sa.article_text(ARTICLE), D(2026, 11, 30))
    assert found["start"] == D(2026, 11, 27) and found["end"] == D(2026, 11, 29)
    assert found["start_time"] == (0, 0) and found["end_time"] == (23, 59)
    assert "11月27日(金)0時から11月29日(日)23時59分" in found["excerpt"]


def test_extract_presale_reads_n_days_without_times():
    text = sa.article_text("<p>先行セールを11月27日(金)から3日間開催</p>")
    found = sa.extract_presale(text, D(2026, 11, 30))
    assert (found["start"], found["end"]) == (D(2026, 11, 27), D(2026, 11, 29))
    assert found["start_time"] is None and found["end_time"] is None


def test_extract_presale_start_only_keeps_end_unknown():
    found = sa.extract_presale("先行セールは11月27日から実施", D(2026, 11, 30))
    assert found["start"] == D(2026, 11, 27) and found["end"] is None


@pytest.mark.parametrize("text", [
    # 本番より後の日付 (先行ではない)
    "先行してお知らせしたキャンペーンは12月1日から実施します。",
    # 長すぎる (別の企画)
    "先行セールを11月10日(火)0時から11月29日(日)23時59分まで開催",
    # 曜日が暦と合わない
    "先行セールを11月27日(木)から3日間開催",
    # 「先行」から遠い日付
    "先行セールについては、詳細が決まり次第、改めてお知らせします。なお、例年の傾向として、11月27日から始まります",
    # 「先行」の語が無い
    "特別セールを11月27日(金)から3日間開催",
    "",
])
def test_extract_presale_rejects_implausible_periods(text):
    assert sa.extract_presale(sa.article_text(text), D(2026, 11, 30)) is None


def test_article_text_drops_scripts_tags_and_control_chars():
    text = sa.article_text("<script>先行セール</script><p>時か\x00ら&amp;</p>")
    assert "先行" not in text and "時から&" in text


@pytest.mark.parametrize("url", [
    "http://prtimes.jp/main/html/rd/p/1.html",
    "https://www.amazon.co.jp/blackfriday",
    "https://example.com/prtimes.jp",
    "",
])
def test_fetch_article_text_refuses_other_hosts_without_fetching(url, monkeypatch):
    monkeypatch.setattr(sa, "fetch", lambda u, **k: pytest.fail("fetched " + u))
    assert sa.fetch_article_text(url) is None


def test_fetch_article_text_failure_is_none(monkeypatch):
    def boom(url, **k):
        raise sa.FeedError("500")
    monkeypatch.setattr(sa, "fetch", boom)
    assert sa.fetch_article_text(SOURCE) is None


def test_fetch_article_text_ignores_note_after_url(monkeypatch):
    seen = []
    monkeypatch.setattr(sa, "fetch", lambda u, **k: seen.append(u) or ARTICLE.encode("utf-8"))
    assert "先行セール" in sa.fetch_article_text(SOURCE + " (本文)")
    assert seen == [SOURCE]


# ---- 確認の issue に添える ----

class FakeGh:
    def __init__(self):
        self.created, self.commented = [], []

    def __call__(self, args):
        if args[:2] == ["api", "-X"]:
            return json.dumps({"items": []})
        if args[:2] == ["issue", "create"]:
            self.created.append(args)
            return "https://github.com/o/r/issues/1\n"
        raise AssertionError(args)


@pytest.fixture
def files(tmp_path, monkeypatch):
    import yaml

    def write(events, calendar_ids=("black-friday",)):
        p = tmp_path / "sale_events.yaml"
        p.write_text(yaml.safe_dump(events, allow_unicode=True), encoding="utf-8")
        monkeypatch.setattr(scr, "SALE_EVENTS", p)
        cal = tmp_path / "sale_calendar.yaml"
        cal.write_text(yaml.safe_dump([e for e in REAL_CALENDAR if e["id"] in calendar_ids],
                                      allow_unicode=True), encoding="utf-8")
        monkeypatch.setattr(scr, "CALENDAR", cal)
    monkeypatch.setattr(sa, "collect", lambda *a, **k: ({}, []))
    return write


def _body(args):
    return args[args.index("--body") + 1]


def test_presale_issue_carries_excerpt_and_yaml(files, monkeypatch):
    files([BF_AUTO])
    fetched = []
    monkeypatch.setattr(sa, "fetch", lambda u, **k: fetched.append(u) or ARTICLE.encode("utf-8"))
    gh = FakeGh()
    monkeypatch.setattr(scr, "_gh", gh)
    before = scr.SALE_EVENTS.read_text(encoding="utf-8")
    assert scr.main(["--repo", "o/r", "--today", "2026-11-20"]) == 0
    body = _body(gh.created[0])
    assert "## 出典の本文から読んだ先行セール" in body
    assert 'start: "2026-11-27T00:00:00+09:00"' in body
    assert 'end: "2026-11-29T23:59:59+09:00"' in body
    assert "Amazon ブラックフライデー 先行セール" in body
    assert fetched == [SOURCE]
    # サイトの日程には書かない
    assert scr.SALE_EVENTS.read_text(encoding="utf-8") == before


def test_presale_issue_without_times_uses_question_marks(files, monkeypatch):
    files([BF_AUTO])
    monkeypatch.setattr(sa, "fetch", lambda u, **k: "<p>先行セールを11月27日から実施</p>".encode())
    gh = FakeGh()
    monkeypatch.setattr(scr, "_gh", gh)
    assert scr.main(["--repo", "o/r", "--today", "2026-11-20"]) == 0
    body = _body(gh.created[0])
    assert 'start: "2026-11-27T??:??:??+09:00"' in body
    assert 'end: "????-??-??T??:??:??+09:00"' in body


@pytest.mark.parametrize("fetch_result, phrase", [
    (sa.FeedError("500"), "自動では読めませんでした"),
    ("<p>本文に先行の話は無い</p>", "自動では読み取れませんでした"),
])
def test_presale_issue_still_created_when_scan_fails(files, monkeypatch, fetch_result, phrase):
    files([BF_AUTO])

    def fake(url, **k):
        if isinstance(fetch_result, Exception):
            raise fetch_result
        return fetch_result.encode("utf-8")
    monkeypatch.setattr(sa, "fetch", fake)
    gh = FakeGh()
    monkeypatch.setattr(scr, "_gh", gh)
    assert scr.main(["--repo", "o/r", "--today", "2026-11-20"]) == 0
    assert len(gh.created) == 1
    body = _body(gh.created[0])
    assert phrase in body and "## やること" in body
    assert "## 出典の本文から読んだ" not in body


def test_presale_without_source_does_not_fetch(files, monkeypatch):
    files([_event("black-friday-2026", "Amazon ブラックフライデー",
                  "2026-11-30T00:00:00+09:00", "2026-12-07T23:59:59+09:00", source=None)])
    monkeypatch.setattr(sa, "fetch", lambda u, **k: pytest.fail("fetched"))
    gh = FakeGh()
    monkeypatch.setattr(scr, "_gh", gh)
    assert scr.main(["--repo", "o/r", "--today", "2026-11-20"]) == 0
    assert len(gh.created) == 1


def test_only_the_written_presale_is_fetched(files, monkeypatch):
    prime = _event("prime-kanshasai-2026", "Amazon プライム感謝祭",
                   "2026-10-20T00:00:00+09:00", "2026-10-23T23:59:59+09:00",
                   source="https://prtimes.jp/main/html/rd/p/1.html")
    files([BF_AUTO, prime], calendar_ids=("black-friday", "prime-kanshasai"))
    fetched = []
    monkeypatch.setattr(sa, "fetch", lambda u, **k: fetched.append(u) or b"<p></p>")
    gh = FakeGh()
    monkeypatch.setattr(scr, "_gh", gh)
    assert scr.main(["--repo", "o/r", "--today", "2026-10-10"]) == 0
    # 開始が近いプライム感謝祭の 1 件だけ書き、本文もその 1 回だけ読む
    assert len(gh.created) == 1 and "prime-kanshasai-2026" in _body(gh.created[0])
    assert fetched == ["https://prtimes.jp/main/html/rd/p/1.html"]


def test_near_presale_goes_before_far_announcement(files, monkeypatch):
    files([BF_AUTO])
    monkeypatch.setattr(sa, "fetch", lambda u, **k: b"<p></p>")
    far = {"event_id": "adhoc-yahoo-2026-12-abcdef", "calendar_id": None, "shop": "yahoo",
           "name": "Yahoo!ショッピング X祭", "year": "2026年12月",
           "periods": [{"start": D(2026, 12, 15), "end": D(2026, 12, 20),
                        "start_time": None, "end_time": None}],
           "official_periods": [], "reference_periods": [],
           "sources": [{"feed": "PR TIMES（LINEヤフー）", "news": False, "title": "t",
                        "link": "https://prtimes.jp/main/html/rd/p/2.html",
                        "published": D(2026, 11, 19)}]}
    monkeypatch.setattr(sa, "collect", lambda *a, **k: ({far["event_id"]: far}, []))
    gh = FakeGh()
    monkeypatch.setattr(scr, "_gh", gh)
    assert scr.main(["--repo", "o/r", "--today", "2026-11-20"]) == 0
    assert len(gh.created) == 1
    assert _body(gh.created[0]).startswith("<!-- sale-presale:black-friday-2026 -->")


# ---- 公式の題名を緩く読む ----

def _detect(title, published, today=None):
    item = {"title": title, "link": SOURCE, "published": published}
    return sa.detect([(AMAZON_OFFICIAL, [item])], REAL_CALENDAR, set(), today or published)


def test_official_title_without_kaisai_is_candidate_but_not_auto():
    found = _detect("Amazon「ブラックフライデー」11/27(金)0:00〜12/4(金)23:59に実施",
                    D(2026, 11, 15))
    cand = found["black-friday-2026"]
    assert [(p["start"], p["end"]) for p in cand["periods"]] == [(D(2026, 11, 27), D(2026, 12, 4))]
    assert cand["official_periods"] == []
    assert not sa.auto_eligible(cand)
    # 自動登録の出典 (dated) にもしない
    assert not cand["sources"][0].get("dated")


def test_official_title_with_start_only_is_candidate_with_open_end():
    found = _detect("Amazon「初売り」1/3スタート", D(2026, 12, 27))
    cand = found["hatsuuri-2027"]
    assert cand["periods"][0]["start"] == D(2027, 1, 3) and cand["periods"][0]["end"] is None
    assert not sa.auto_eligible(cand)


def test_strict_official_title_still_auto_eligible():
    found = _detect("Amazon「プライムデー」を2026年7月14日(火)0時から7月15日(水)23時59分まで開催",
                    D(2026, 6, 25))
    cand = found["prime-day-2026"]
    assert len(cand["official_periods"]) == 1 and sa.auto_eligible(cand)
    assert cand["sources"][0].get("dated")


def test_survey_title_is_not_candidate():
    assert _detect("Amazon「プライムデー」の開催に向けた意識調査を実施", D(2026, 6, 20)) == {}


def test_strict_and_loose_official_titles_together_stay_auto_eligible():
    strict = {"title": "Amazon「プライムデー」を2026年7月14日(火)0時から7月15日(水)23時59分まで開催",
              "link": SOURCE, "published": D(2026, 6, 25)}
    loose = {"title": "Amazon「プライムデー」7/14〜7/15(水)", "link": SOURCE,
             "published": D(2026, 6, 26)}
    found = sa.detect([(AMAZON_OFFICIAL, [strict, loose])], REAL_CALENDAR, set(), D(2026, 6, 26))
    cand = found["prime-day-2026"]
    # 緩い方は同じ日程として periods にまとまり、関門は厳密な 1 件だけで見る
    assert len(cand["official_periods"]) == 1 and sa.auto_eligible(cand)


# ---- レビューの反映 (agy, 2026-12-02) ----

@pytest.mark.parametrize("text", [
    # 「先行セール」以外の「先行」は別の企画
    "目玉商品を11月20日(金)0時から11月24日(火)23時59分まで先行公開",
    "ポイントキャンペーンの先行エントリーを11月20日(金)0時から11月26日(木)23時59分まで実施",
    "「プライムデー」に先行して関連イベントを6月27日(金)0時から6月29日(日)23時59分まで開催",
    # 文をまたいだ別の企画の期間
    "先行セールも実施します。スタンプラリーは11月20日(金)0時から11月23日(月)23時59分まで開催",
    "先行セールも実施します\nスタンプラリーは11月20日(金)0時から11月23日(月)23時59分まで開催",
])
def test_extract_presale_ignores_other_campaigns(text):
    assert sa.extract_presale(sa.article_text(text), D(2026, 11, 30)) is None


def test_extract_presale_takes_nearest_date_not_later_range():
    text = "先行セールは11月27日(金)から、事前キャンペーンは11月20日(金)0時から11月22日(日)23時59分まで"
    found = sa.extract_presale(text, D(2026, 11, 30))
    assert found["start"] == D(2026, 11, 27) and found["end"] is None


def test_real_presale_beats_timed_other_campaign():
    text = ("先行セールを11月27日(金)から3日間開催。"
            "目玉商品を11月20日(金)0時から11月24日(火)23時59分まで先行公開")
    found = sa.extract_presale(text, D(2026, 11, 30))
    assert (found["start"], found["end"]) == (D(2026, 11, 27), D(2026, 11, 29))


def test_about_amazon_host_is_allowed(monkeypatch):
    seen = []
    monkeypatch.setattr(sa, "fetch", lambda u, **k: seen.append((u, k)) or b"<p>x</p>")
    assert sa.fetch_article_text("https://www.aboutamazon.jp/news/x") == "\nx\n"
    assert seen == [("https://www.aboutamazon.jp/news/x", {"hosts": sa.ARTICLE_HOSTS})]


@pytest.mark.parametrize("newurl, ok", [
    ("https://prtimes.jp/main/html/rd/p/2.html", True),
    ("https://www.amazon.co.jp/blackfriday", False),
    ("http://prtimes.jp/main/html/rd/p/2.html", False),
])
def test_redirect_is_locked_to_allowed_hosts(newurl, ok):
    import urllib.request
    handler = sa._HostLockedRedirect(sa.ARTICLE_HOSTS)
    req = urllib.request.Request("https://prtimes.jp/main/html/rd/p/1.html")
    if ok:
        assert handler.redirect_request(req, None, 302, "Found", {}, newurl).full_url == newurl
    else:
        with pytest.raises(sa.FeedError):
            handler.redirect_request(req, None, 302, "Found", {}, newurl)


def test_presale_comment_on_open_reminder_also_carries_yaml(files, monkeypatch):
    files([BF_AUTO])
    monkeypatch.setattr(sa, "fetch", lambda u, **k: ARTICLE.encode("utf-8"))
    reminder = "sale-calendar-reminder:black-friday-2026"
    commented = []

    def gh(args):
        if args[:3] == ["api", "-X", "GET"] and "/comments" in args[3]:
            return "[]"
        if args[:2] == ["api", "-X"]:
            query = next(a for a in args if a.startswith("q="))
            items = ([{"number": 7, "state": "open", "body": "<!-- {} -->".format(reminder)}]
                     if '"{}"'.format(reminder) in query else [])
            return json.dumps({"items": items})
        if args[:2] == ["issue", "comment"]:
            commented.append(args)
            return "https://github.com/o/r/issues/7#issuecomment-1\n"
        raise AssertionError(args)
    monkeypatch.setattr(scr, "_gh", gh)
    assert scr.main(["--repo", "o/r", "--today", "2026-11-20"]) == 0
    assert len(commented) == 1
    body = _body(commented[0])
    assert body.startswith("<!-- sale-presale:black-friday-2026 -->")
    assert 'start: "2026-11-27T00:00:00+09:00"' in body
