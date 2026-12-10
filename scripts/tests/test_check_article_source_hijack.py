"""check_article_source_hijack: 記事の出典ドメインの入れ替わり点検 (muse-inbox#8)。"""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import check_article_source_hijack as c  # noqa: E402


def test_parked_page_is_flagged():
    assert c.classify("minimeis.jp", "", "This domain is for sale Re-visit the page") == "parked"
    assert c.classify("example.jp", "", "このドメインは販売中です") == "parked"


def test_gambling_title_is_flagged_but_body_spam_is_not():
    title = "토토사이트: 메이저토토 관련 종합 정보 활용 방법 안전 가이드"
    assert c.classify("koha9.com", title, "") == "gambling"
    # コメント欄のスパム (本文の casino・porn) では当たらない
    body = "TAKUMI ZOO レビュー " * 20 + "Slot casino References porn"
    assert c.classify("aruessussu.com", "TAKUMI ZOO レビュー", body) is None


def test_hangul_page_is_flagged_except_korean_domains():
    text = "가나다라마바사" * 50
    assert c.classify("example.com", "x", text) == "foreign_script"
    assert c.classify("www.e-future.co.kr", "이퓨쳐", text) is None
    # 日本語の記事に少し韓国語が混ざっても当たらない
    assert c.classify("example.com", "x", "ひらがなカタカナ" * 100 + "가나다" * 80) is None


def test_ordinary_review_is_not_flagged():
    assert c.classify("blog.example.jp", "積み木は何歳から？", "積み木 Essex sex xxx") is None


def _write(path, sources):
    path.write_text(json.dumps({"sources": sources}, ensure_ascii=False), encoding="utf-8")


def test_collect_keeps_third_party_and_listed_hosts_only(tmp_path):
    _write(tmp_path / "2026-01-01-B0TEST0001.json", [
        {"id": "s1", "url": "https://koha9.com/kumon-ikimonocard/"},
        {"id": "s2", "url": "https://www.amazon.co.jp/dp/B0TEST0001"},
        {"id": "s3", "url": "https://www.youtube.com/watch?v=x"},
        {"id": "s4", "url": "https://ameblo.jp/someone/entry-1.html"},
        {"id": "s5", "url": "https://blog.example.jp/review/"},
    ])
    _write(tmp_path / "2026-01-02-B0TEST0002.json", [
        {"id": "s1", "url": "https://blog.example.jp/review/"},
    ])
    (tmp_path / "broken.json").write_text("[1, 2]", encoding="utf-8")
    hosts = c.collect(tmp_path)
    assert set(hosts) == {"koha9.com", "blog.example.jp"}
    assert hosts["blog.example.jp"]["urls"] == ["https://blog.example.jp/review/"]
    assert len(hosts["blog.example.jp"]["articles"]) == 2


def test_listed_host_still_cited_fails_without_fetching(tmp_path, monkeypatch, capsys):
    _write(tmp_path / "2026-01-01-B0TEST0001.json", [
        {"id": "s1", "url": "https://koha9.com/kumon-ikimonocard/"},
    ])
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setattr(c, "fetch", lambda url, timeout: (_ for _ in ()).throw(AssertionError("fetched")))
    assert c.main(["--articles", str(tmp_path)]) == 1
    assert "koha9.com" in capsys.readouterr().out


def test_clean_run_exits_zero(tmp_path, monkeypatch):
    _write(tmp_path / "2026-01-01-B0TEST0001.json", [
        {"id": "s1", "url": "https://blog.example.jp/review/"},
    ])
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setattr(c, "fetch", lambda url, timeout: ("ok", "積み木のレビュー", "積み木で遊んだ"))
    assert c.main(["--articles", str(tmp_path)]) == 0


def test_thai_page_is_flagged_except_thai_domains():
    # muse-inbox#10: pompkins.com がタイの飲食店向けサービスに入れ替わっていた
    text = "ระบบรับออเดอร์บน LINE OA สำหรับร้านอาหาร " * 20
    assert c.classify("pompkins.com", "POMPKINS OA", text) == "foreign_script"
    assert c.classify("www.example.co.th", "x", text) is None
    assert c.classify("blog.example.jp", "x", "ひらがなカタカナ" * 200 + "ภาษาไทย" * 40) is None


def test_placeholder_sources_fail_without_fetching(tmp_path, monkeypatch, capsys):
    # muse-inbox#9: 数合わせの架空の出典
    _write(tmp_path / "2026-01-01-B0TEST0001.json", [
        {"id": "s1", "url": "https://www.example.com/mock1"},
        {"id": "s2", "url": "https://news.yahoo.co.jp/articles/dummy"},
        {"id": "s3", "url": "https://ameblo.jp/someone/entry-1.html"},
    ])
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setattr(c, "fetch", lambda url, timeout: (_ for _ in ()).throw(AssertionError("fetched")))
    assert c.main(["--articles", str(tmp_path)]) == 1
    out = capsys.readouterr().out
    assert "https://www.example.com/mock1" in out
    assert "https://news.yahoo.co.jp/articles/dummy" in out
    assert "ameblo.jp" not in out.split("### 実在しない出典")[1].split("::error::")[0]
