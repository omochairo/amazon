"""型違いへの言及が無い記事を書き直しの待ちに積む・書き手に型違いを渡す (navi-brain#211 L3)。

対象: scripts/series_rewrite.py、writer_lane.series_rewrite_picks、build_jules_prompt._series_note。
"""
import json
import os
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import series_rewrite as sr  # noqa: E402


def _article(d, date, asin, name, *, brand="Apitor", age="6歳以上", htc="選び方の文。" * 20):
    (d / f"{date}-{asin}.json").write_text(json.dumps({
        "product": {"asin": asin, "name": name, "brand": brand, "target_age": age},
        "narrative": {"how_to_choose": htc},
    }, ensure_ascii=False), encoding="utf-8")


@pytest.fixture
def arts(tmp_path, monkeypatch):
    monkeypatch.setattr(sr, "_CACHE", {})
    d = tmp_path / "articles"
    d.mkdir()
    return d


def test_load_articles_keeps_newest_body_and_skips_side_files(arts):
    _article(arts, "2026-01-01", "B0000000R1", "古い名前")
    _article(arts, "2026-06-01", "B0000000R1", "Apitor Robot R")
    (arts / "2026-06-01-B0000000R1.seo.json").write_text("{}", encoding="utf-8")
    got = sr.load_articles(str(arts))
    assert list(got) == ["B0000000R1"]
    assert got["B0000000R1"]["name"] == "Apitor Robot R"
    assert got["B0000000R1"]["slug"] == "2026-06-01-B0000000R1"


def test_rewrite_candidates_skip_mentioned_and_protected_and_order(arts):
    _article(arts, "2026-03-01", "B0000000R1", "Apitor Robot R")
    _article(arts, "2026-02-01", "B0000000J1", "Apitor Robot J",
             htc="Robot R は 6 歳から。" * 10)  # 型違いに触れている → 積まない
    _article(arts, "2026-01-01", "B0000000S1", "Apitor Robot S")
    _article(arts, "2026-04-01", "B0000000E1", "Apitor Robot E")
    _article(arts, "2026-01-01", "B0000000Z1", "まったく別の商品")  # 型違いが無い
    imp = {"B0000000E1": 50, "B0000000S1": 500}  # S は表示が多いので守る
    got = sr.rewrite_candidates(str(arts), imp, exclude=(), protect_min=200)
    assert "B0000000J1" not in got
    assert "B0000000S1" not in got
    assert "B0000000Z1" not in got
    assert got == ["B0000000E1", "B0000000R1"]  # 表示回数の多い順


def test_rewrite_candidates_respect_exclude(arts):
    _article(arts, "2026-03-01", "B0000000R1", "Apitor Robot R")
    _article(arts, "2026-03-01", "B0000000J1", "Apitor Robot J")
    got = sr.rewrite_candidates(str(arts), {}, exclude={"B0000000R1"}, protect_min=200)
    assert got == ["B0000000J1"]


def test_article_with_possible_duplicate_sibling_is_not_queued(arts):
    # 型違いの名前が自分の名前を丸ごと含む (同じ商品の別出品・色違いかもしれない) 記事は積まず、
    # 書き手にもその型違いを渡さない
    _article(arts, "2026-03-01", "B0000000T1", "Apitor TREEスロープ")
    _article(arts, "2026-03-01", "B0000000T2", "Apitor エデュテ TREEスロープ")
    assert "B0000000T1" not in sr.rewrite_candidates(str(arts), {}, protect_min=200)
    assert sr.siblings_for("B0000000T1", str(arts)) == []


def test_prompt_note_lists_names_and_ages_but_no_asin(arts):
    _article(arts, "2026-03-01", "B0000000R1", "Apitor Robot R")
    _article(arts, "2026-03-01", "B0000000J1", "Apitor Robot J", age="7歳以上")
    note = sr.prompt_note("B0000000R1", str(arts))
    assert "【同じシリーズの型違い" in note
    assert "Apitor Robot J（対象年齢: 7歳以上）" in note
    assert "B0000000J1" not in note
    assert "価格・ASIN コードも書かないでください" in note


def test_prompt_note_empty_without_siblings(arts):
    _article(arts, "2026-03-01", "B0000000R1", "Apitor Robot R")
    assert sr.prompt_note("B0000000R1", str(arts)) == ""


def test_series_note_is_best_effort(monkeypatch):
    import build_jules_prompt as bjp

    def boom(*a, **k):
        raise RuntimeError("x")
    monkeypatch.setattr(sr, "prompt_note", boom)
    assert bjp._series_note("B0000000R1") == ""


# ---------------------------------------------------------------- writer_lane

def _marker(q, asin, old_slug):
    q.mkdir(parents=True, exist_ok=True)
    (q / f"{asin}.json").write_text(json.dumps({"asin": asin, "old_slug": old_slug}), encoding="utf-8")


@pytest.fixture
def series_repo(tmp_path, monkeypatch):
    monkeypatch.setattr(sr, "_CACHE", {})
    monkeypatch.chdir(tmp_path)
    d = tmp_path / "data" / "articles"
    d.mkdir(parents=True)
    for i, letter in enumerate("RJSEBX"):
        _article(d, f"2026-0{i + 1}-01", f"B000000{letter}01", f"Apitor Robot {letter}")
    import rewrite_queue
    monkeypatch.setattr(rewrite_queue, "pick_excluded_asins", lambda asins, **k: set())
    monkeypatch.setattr(rewrite_queue, "has_prompt_source", lambda asin, *a: True)
    monkeypatch.setattr(rewrite_queue, "is_generatable", lambda asin: True)
    return tmp_path


def _now():
    import datetime as dt
    return dt.datetime(2026, 12, 3, tzinfo=dt.timezone.utc)


WAIT = {"checked_at": "2026-12-01", "recheck_after": "2026-12-30"}


def test_series_picks_fill_up_to_ready_target(series_repo):
    import writer_lane as wl
    q = series_repo / "data" / "rewrite_queue"
    _marker(q, "B000000R01", "2026-01-01-B000000R01")  # 今書ける待ち 1 件
    got = wl.series_rewrite_picks({}, "data/articles", str(q), ready_target=3, impressions={})
    assert len(got) == 2
    assert "B000000R01" not in got  # 既に印がある


def test_series_picks_do_not_count_waiting_markers_as_ready(series_repo):
    import writer_lane as wl
    q = series_repo / "data" / "rewrite_queue"
    _marker(q, "B000000R01", "2026-01-01-B000000R01")
    status = {"B000000R01": {"state": "article_short", **WAIT},   # 待ちの印は今書ける数に入れない
              "B000000J01": {"state": "insufficient", **WAIT}}    # 出典の状態が待ちの商品は選ばない
    got = wl.series_rewrite_picks(status, "data/articles", str(q), ready_target=2, impressions={},
                                  clock=_now)
    assert len(got) == 2
    assert "B000000J01" not in got


def test_series_picks_stop_when_ready_or_at_ceiling(series_repo):
    import writer_lane as wl
    q = series_repo / "data" / "rewrite_queue"
    _marker(q, "B000000R01", "2026-01-01-B000000R01")
    _marker(q, "B000000J01", "2026-02-01-B000000J01")
    assert wl.series_rewrite_picks({}, "data/articles", str(q), ready_target=2, impressions={}) == []
    assert wl.series_rewrite_picks({}, "data/articles", str(q), ready_target=5, ceiling=2,
                                   impressions={}) == []


def test_series_picks_skip_what_the_lane_cannot_write(series_repo, monkeypatch):
    import rewrite_queue
    import writer_lane as wl
    q = series_repo / "data" / "rewrite_queue"
    monkeypatch.setattr(rewrite_queue, "is_generatable", lambda asin: asin != "B000000R01")
    monkeypatch.setattr(rewrite_queue, "has_prompt_source", lambda asin, *a: asin != "B000000J01")
    got = wl.series_rewrite_picks({}, "data/articles", str(q), ready_target=10, impressions={})
    assert "B000000R01" not in got and "B000000J01" not in got
    assert got


def test_waiting_with_past_recheck_counts_as_ready(series_repo):
    import writer_lane as wl
    q = series_repo / "data" / "rewrite_queue"
    _marker(q, "B000000R01", "2026-01-01-B000000R01")
    status = {"B000000R01": {"state": "article_short", "recheck_after": "2026-11-01"}}  # 期限が来た
    assert wl.series_rewrite_picks(status, "data/articles", str(q), ready_target=1, impressions={},
                                   clock=_now) == []


def test_backlog_does_not_count_source_waiting_markers(series_repo, monkeypatch):
    import rewrite_queue
    import source_status
    q = series_repo / "data" / "rewrite_queue"
    _marker(q, "B000000R01", "2026-01-01-B000000R01")
    _marker(q, "B000000J01", "2026-02-01-B000000J01")
    source_status.save(source_status.REPO_PATH, {"B000000R01": {"state": "article_short", **WAIT}})
    got = rewrite_queue.backlog_asins("data/articles", str(q), closed_prs_path="", now=_now())
    assert got == {"B000000J01"}


def test_cache_follows_article_changes(arts):
    _article(arts, "2026-03-01", "B0000000R1", "Apitor Robot R")
    assert sr.siblings_for("B0000000R1", str(arts)) == []
    _article(arts, "2026-03-01", "B0000000J1", "Apitor Robot J")
    assert [s["name"] for s in sr.siblings_for("B0000000R1", str(arts))] == ["Apitor Robot J"]


def test_list_how_to_choose_is_read(arts):
    _article(arts, "2026-03-01", "B0000000R1", "Apitor Robot R", htc=["前置き", "Robot J は 7 歳から"])
    _article(arts, "2026-03-01", "B0000000J1", "Apitor Robot J")
    assert "B0000000R1" not in sr.rewrite_candidates(str(arts), {}, protect_min=200)


def test_backlog_reads_given_status_path(series_repo, tmp_path):
    import rewrite_queue
    import source_status
    q = series_repo / "data" / "rewrite_queue"
    _marker(q, "B000000R01", "2026-01-01-B000000R01")
    other = tmp_path / "other_status.json"
    source_status.save(other, {"B000000R01": {"state": "insufficient", **WAIT}})
    assert rewrite_queue.backlog_asins("data/articles", str(q), closed_prs_path="", now=_now(),
                                       status_path=str(other)) == set()
    assert rewrite_queue.backlog_asins("data/articles", str(q), closed_prs_path="", now=_now(),
                                       status_path=str(tmp_path / "missing.json")) == {"B000000R01"}


def test_source_waiting_markers_do_not_fill_the_ceiling(series_repo):
    """出典待ちの印は数週間残る。天井に数えると、書ける商品があっても何も積まなくなる (2026-12-30)。"""
    import writer_lane as wl
    q = series_repo / "data" / "rewrite_queue"
    _marker(q, "B000000R01", "2026-01-01-B000000R01")
    _marker(q, "B000000J01", "2026-02-01-B000000J01")
    status = {a: {"state": "article_short", **WAIT} for a in ("B000000R01", "B000000J01")}
    kw = dict(ready_target=1, ceiling=2, impressions={}, clock=_now)
    assert len(wl.series_rewrite_picks(status, "data/articles", str(q), **kw)) == 1
    assert wl.series_rewrite_picks(status, "data/articles", str(q), all_ceiling=2, **kw) == []
