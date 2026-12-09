"""A レーンの検出を週 1 本のまとめ Issue に束ねる仕組みのテスト。

`_analytics_digest.py` / `open_analytics_digest.py` と、まとめ Issue に入った
マーカーが従来の重複判定・期限切れ掃除・A-1 の A-3 抑止でそのまま効くことを見る。
gh CLI は呼ばない。
"""
from __future__ import annotations

import datetime as dt
import subprocess
from unittest.mock import patch

import pytest

from scripts import (
    open_analytics_digest,
    open_cannibalization_issues,
    open_low_ctr_issues,
    open_opportunity_issues,
    open_orphan_issues,
    open_engagement_drop_issues,
    open_query_intent_issues,
)
from scripts._analytics_closed_keys import extract_dedup_keys
from scripts._analytics_digest import ENV_VAR, queue_item, read_items, split_sections
from scripts._analytics_issue_expiry import find_expiry
from scripts._analytics_issue_search import extract_marked_keys

RANGE = {"start": "2026-11-26", "end": "2026-12-03"}


@pytest.fixture
def digest_path(tmp_path, monkeypatch):
    p = tmp_path / "digest.jsonl"
    monkeypatch.setenv(ENV_VAR, str(p))
    return p


def _a2_item(page: str) -> tuple[str, str]:
    d = {"page": page, "impressions": 120, "clicks": 3, "ctr": 0.025,
         "position": 13.0, "top_queries": []}
    return (f"[A-2] Opportunity page (pos 13.0): {page} (imp=120, clicks=3)",
            open_opportunity_issues.render_body(d, src_range=RANGE))


def _a3_item(query: str, pages: list[str]) -> tuple[str, str]:
    d = {"query": query, "total_impressions": 30,
         "competing_page_count": len(pages), "total_clicks": 2,
         "top_share": 0.5, "best_position": 9.0, "pages": [
        {"page": p, "impressions": 15, "clicks": 1, "ctr": 0.066, "position": 9.0}
        for p in pages
    ]}
    return (f'[A-3] Query cannibalization: "{query}" ({len(pages)} URLs, imp=30)',
            open_cannibalization_issues.render_body(d, src_range=RANGE))


# ---- queue -------------------------------------------------------------


def test_queue_item_noop_without_env(monkeypatch):
    monkeypatch.delenv(ENV_VAR, raising=False)
    assert queue_item("t", "b") is False
    assert read_items() == []


def test_queue_and_read_keep_order(digest_path):
    assert queue_item("[A-1] one", "b1")
    assert queue_item("[A-7] two", "b2")
    assert [i["title"] for i in read_items()] == ["[A-1] one", "[A-7] two"]


def test_read_items_skips_malformed_lines(digest_path):
    digest_path.write_text('{"title": "ok", "body": "b"}\nnot json\n{"x": 1}\n',
                           encoding="utf-8")
    assert [i["title"] for i in read_items()] == ["ok"]


@pytest.mark.parametrize("mod", [
    open_cannibalization_issues, open_low_ctr_issues, open_opportunity_issues,
    open_engagement_drop_issues, open_orphan_issues, open_query_intent_issues,
])
def test_every_opener_queues_instead_of_creating(mod, digest_path):
    with patch("subprocess.run") as run:
        out = mod.create_issue("owner/repo", "[A-9] t", "body")
    run.assert_not_called()
    assert "queued" in out
    assert read_items() == [{"title": "[A-9] t", "body": "body"}]


def test_opener_still_creates_without_env(monkeypatch):
    monkeypatch.delenv(ENV_VAR, raising=False)
    done = subprocess.CompletedProcess([], 0, stdout="https://x/1\n", stderr="")
    with patch("scripts.open_opportunity_issues.subprocess.run", return_value=done) as run:
        assert open_opportunity_issues.create_issue("o/r", "t", "b") == "https://x/1"
    run.assert_called_once()


# ---- digest body -------------------------------------------------------


def test_digest_body_keeps_every_dedup_marker():
    items = [dict(zip(("title", "body"), _a2_item("https://n/a/"))),
             dict(zip(("title", "body"), _a3_item("q1", ["https://n/b/", "https://n/c/"])))]
    body = open_analytics_digest.render_body(items, expiry=dt.date(2026, 12, 17))
    # opener の重複判定 (search の本文から拾う)
    assert extract_marked_keys([{"body": body}], "a2-opp-page:") == {"https://n/a/"}
    assert extract_marked_keys([{"body": body}], "a3-cannibal:") == {"q1"}
    # closer → opener の受け渡し
    keys = extract_dedup_keys(body)
    assert keys["a2-opp-page:"] == ["https://n/a/"]
    assert keys["a3-cannibal:"] == ["q1"]


def test_digest_expiry_is_the_earliest_item_and_comes_first():
    early = {"title": "[A-1] e", "body": "<!-- analytics-expires:2026-12-10 -->\nx"}
    late = {"title": "[A-2] l", "body": "<!-- analytics-expires:2026-12-17 -->\ny"}
    exp = open_analytics_digest.digest_expiry([late, early], today=dt.date(2026, 12, 6))
    assert exp == dt.date(2026, 12, 10)
    body = open_analytics_digest.render_body([late, early], expiry=exp)
    # closer は本文の最初の期限マーカーを読む
    assert find_expiry(body) == dt.date(2026, 12, 10)


def test_digest_expiry_falls_back_when_items_have_none():
    exp = open_analytics_digest.digest_expiry([{"title": "t", "body": "b"}],
                                              today=dt.date(2026, 12, 6))
    assert exp == dt.date(2026, 12, 20)


def test_split_sections_separates_items():
    items = [{"title": "[A-1] a", "body": "AAA"}, {"title": "[A-2] b", "body": "BBB"}]
    body = open_analytics_digest.render_body(items, expiry=dt.date(2026, 12, 17))
    secs = split_sections(body)
    assert len(secs) == 2
    assert "AAA" in secs[0] and "BBB" not in secs[0]
    assert "BBB" in secs[1]
    assert split_sections("plain") == ["plain"]


def test_title_counts_by_kind():
    items = [{"title": "[A-3] x", "body": ""}, {"title": "[A-3] y", "body": ""},
             {"title": "[A-7] z", "body": ""}]
    t = open_analytics_digest.render_title(items, today=dt.date(2026, 12, 13), part=1, parts=1)
    assert t == "[A] 検索データの週次所見 2026-12-13（3 件: A-3 2・A-7 1）"
    t2 = open_analytics_digest.render_title(items, today=dt.date(2026, 12, 13), part=2, parts=3)
    assert t2.endswith("[2/3]")


def test_chunk_items_respects_limit_and_order():
    items = [{"title": f"[A-1] {i}", "body": "x" * 400} for i in range(5)]
    chunks = open_analytics_digest.chunk_items(items, limit=1000)
    assert [len(c) for c in chunks] == [2, 2, 1]
    assert [i["title"] for c in chunks for i in c] == [i["title"] for i in items]


def test_main_creates_one_issue_for_many_items(digest_path, monkeypatch):
    for i in range(20):
        queue_item(*_a2_item(f"https://n/p{i}/"))
    calls = []

    def fake_create(repo, title, body):
        calls.append((repo, title, body))
        return "https://x/1"

    monkeypatch.setattr(open_analytics_digest, "create_issue", fake_create)
    assert open_analytics_digest.main(["--repo", "o/r"]) == 0
    assert len(calls) == 1
    assert "20 件" in calls[0][1]
    assert len(calls[0][2]) < 65_536


def test_main_noop_when_nothing_queued(digest_path, monkeypatch):
    monkeypatch.setattr(open_analytics_digest, "create_issue",
                        lambda *a: pytest.fail("must not create"))
    assert open_analytics_digest.main(["--repo", "o/r"]) == 0


# ---- A-1 の A-3 抑止 ----------------------------------------------------


def test_a3_urls_ignores_url_rows_of_other_kinds():
    items = [dict(zip(("title", "body"), _a2_item("https://n/a2-only/"))),
             dict(zip(("title", "body"), _a3_item("q", ["https://n/b/", "https://n/c/"])))]
    body = open_analytics_digest.render_body(items, expiry=dt.date(2026, 12, 17))
    assert sorted(open_low_ctr_issues._a3_urls(body)) == ["https://n/b/", "https://n/c/"]


def test_a3_urls_on_a_plain_a3_issue():
    _, body = _a3_item("q", ["https://n/b/"])
    assert open_low_ctr_issues._a3_urls(body) == ["https://n/b/"]


def test_pending_a3_urls_reads_this_runs_queue(digest_path):
    queue_item(*_a3_item("q", ["https://n/b/"]))
    queue_item(*_a2_item("https://n/a/"))
    assert open_low_ctr_issues.pending_a3_urls() == {"https://n/b/"}


def test_summary_title_is_html_escaped():
    out = open_analytics_digest.render_item({"title": '[A-3] "a<b & c"', "body": "x"})
    assert "<summary>[A-3] &quot;a&lt;b &amp; c&quot;</summary>" in out


def test_main_keeps_going_when_one_part_fails(digest_path, monkeypatch):
    for i in range(3):
        queue_item(f"[A-1] {i}", "x" * 400)
    monkeypatch.setattr(open_analytics_digest, "MAX_BODY_CHARS", 1000)
    monkeypatch.setattr(open_analytics_digest, "chunk_items",
                        lambda items, limit=1000: [[it] for it in items])
    made = []

    def fake_create(repo, title, body):
        if "[2/3]" in title:
            raise subprocess.CalledProcessError(1, ["gh"], stderr="boom")
        made.append(title)
        return "https://x/1"

    monkeypatch.setattr(open_analytics_digest, "create_issue", fake_create)
    assert open_analytics_digest.main(["--repo", "o/r"]) == 1
    assert len(made) == 2


def test_low_ctr_does_not_comment_in_digest_mode(digest_path, tmp_path, monkeypatch):
    import json as _json
    src = tmp_path / "low.json"
    src.write_text(_json.dumps({"detected": [
        {"page": "https://n/b/", "impressions": 100, "clicks": 0, "ctr": 0.0,
         "position": 8.0, "top_queries": []}], "source_range": RANGE}), encoding="utf-8")
    monkeypatch.setattr(open_low_ctr_issues, "find_existing_taken_urls", lambda repo: set())
    monkeypatch.setattr(open_low_ctr_issues, "find_dismissed_keys", lambda repo, p: set())
    monkeypatch.setattr(open_low_ctr_issues, "find_a3_covered_urls",
                        lambda repo: {"https://n/b/": 300})
    monkeypatch.setattr(open_low_ctr_issues, "comment_suppression",
                        lambda *a: pytest.fail("must not comment"))
    monkeypatch.setattr(open_low_ctr_issues, "already_noted_suppression",
                        lambda *a: pytest.fail("must not look up comments"))
    monkeypatch.setattr("sys.argv", ["x", "--input", str(src), "--repo", "o/r"])
    assert open_low_ctr_issues.main() == 0
    assert read_items() == []
