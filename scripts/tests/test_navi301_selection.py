"""navi-brain#301: 新しい商品 (売れ筋・需要) を先に回し、古い商品で枠を埋めない。Web・gh は呼ばない。"""
from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import article_pick  # noqa: E402
import fetch_third_party_sources as tps  # noqa: E402
import lane_intent  # noqa: E402
import sourced_backlog as sb  # noqa: E402
import writer_lane as wl  # noqa: E402
from test_sourced_backlog import TWO, put  # noqa: E402

NEW1, NEW2, NEW3 = "B0H1111111", "B0G2222222", "B0H3333333"
OLD1, OLD2 = "B0C1111111", "B08222222X"
DAY = dt.date(2026, 12, 30)
NOW = dt.datetime(2026, 12, 30, 3, 0, tzinfo=dt.timezone.utc)


def _window(root, items=(), ranking=()):
    raw = root / "data" / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    (raw / "amazon.json").write_text(json.dumps(
        {"items": [{"asin": a, "lane": lane} for a, lane in items]}), encoding="utf-8")
    (raw / "ranking_pool.json").write_text(json.dumps({"asins": list(ranking)}), encoding="utf-8")


def test_intent_keeps_new_items_after_they_leave_the_window(tmp_path):
    _window(tmp_path, [(NEW1, "demand"), (OLD1, "demand"), (NEW3, "cluster")], [NEW2, OLD2])
    st = tmp_path / "state"
    got = lane_intent.update(st, DAY, root=tmp_path)
    assert {a: e["pool"] for a, e in got.items()} == {NEW1: "demand", NEW2: "ranking-sniper"}
    _window(tmp_path)
    assert set(lane_intent.update(st, DAY + dt.timedelta(days=5), root=tmp_path)) == {NEW1, NEW2}
    assert lane_intent.update(st, DAY + dt.timedelta(days=lane_intent.KEEP_DAYS + 1), root=tmp_path) == {}


def test_intent_survives_broken_files_and_dry_run_does_not_write(tmp_path):
    _window(tmp_path, [(NEW1, "demand")])
    st = tmp_path / "state"
    assert set(lane_intent.update(st, DAY, root=tmp_path, save=False)) == {NEW1}
    assert not (st / lane_intent.FILE_NAME).exists()
    st.mkdir()
    (st / lane_intent.FILE_NAME).write_text("{broken", encoding="utf-8")
    assert lane_intent.load(st) == {}
    assert lane_intent.window(tmp_path / "missing") == {}


def test_new_item_needs_one_site_and_old_item_two(tmp_path):
    put(tmp_path, NEW1, TWO[:1])
    put(tmp_path, OLD1, TWO[:1])
    put(tmp_path, OLD2, TWO)
    assert set(sb.candidates(set(), 10, per_dir=str(tmp_path))) == {NEW1, OLD2}


def test_wanted_drops_and_orders(tmp_path):
    for a in (NEW1, NEW2, OLD1):
        put(tmp_path, a, TWO)
    rank = {NEW1: 0, NEW2: 1}
    assert sb.candidates(set(), 10, per_dir=str(tmp_path), wanted=rank.get) == [NEW2, NEW1]
    # 別の検索で届いた商品でも、足してよい商品でなければ足さない
    assert sb.candidates(set(), 10, per_dir=str(tmp_path), wanted=rank.get, ready={OLD1}) == [NEW2, NEW1]


def test_worth_effort():
    assert wl.worth_effort(NEW1) and wl.worth_effort(NEW2)
    assert not wl.worth_effort(OLD1)
    assert wl.worth_effort(OLD1, cluster=True)


def test_arrived_old_stock_is_not_brought_back(tmp_path):
    status = {a: {"material_pool": p} for a, p in
              ((NEW1, "sourced-backlog"), (OLD1, "sourced-backlog"), (OLD2, "demand"))}
    for a in status:
        put(tmp_path, a, TWO)
    out = wl.material_origins(status, DAY, [], set(), per_dir=str(tmp_path), checker=lambda: None,
                              arrived=[NEW1, OLD1, OLD2], arrived_only=True, allowed=wl.worth_effort)
    assert [o["asin"] for o in out] == [NEW1, OLD2]


def _pick(items, ranking, existing=(), **kw):
    return article_pick.select_candidates(
        [{"asin": a, "lane": lane, "title": "x"} for a, lane in items], set(existing), list(ranking), [], [], "s",
        recent_character_counts={}, **kw)


@pytest.mark.parametrize("seed", range(3))
def test_ranking_puts_new_items_first(seed):
    got = article_pick.select_candidates([], set(), [OLD1, NEW1, OLD2, NEW2], [], [], str(seed),
                                         recent_character_counts={})
    assert {o["asin"] for o in got[:2]} == {NEW1, NEW2}
    assert {o["asin"] for o in got[2:]} == {OLD1, OLD2}


def test_drops_record_why_a_candidate_disappeared():
    class Scorer:
        score_asin = staticmethod(lambda a: a)
        should_defer = staticmethod(lambda a: a == NEW3)

    _pick([(NEW1, "demand"), (NEW3, "demand"), (OLD1, "cluster")], [NEW2, OLD2], existing=[OLD2],
          genre_flagged=lambda a: a == NEW2, same_product=lambda a: "B0C9999999" if a == OLD1 else None,
          scorer=Scorer)
    assert {d["asin"]: (d["pool"], d["reason"]) for d in article_pick.LAST_DROPS} == {
        NEW2: ("ranking-sniper", "genre"), OLD1: ("cluster", "same_product"), NEW3: ("demand", "deferred")}


def test_funnel_counts_each_item_once():
    d = "2026-12-30"
    rows = [
        {"jst_date": d, "event": "pick_drops", "drops": [
            {"asin": NEW1, "pool": "demand", "reason": "deferred"},
            {"asin": NEW2, "pool": "demand", "reason": "deferred"},
            {"asin": OLD1, "pool": "ranking-sniper", "reason": "genre"}]},
        {"jst_date": d, "event": "skip_sources", "asin": NEW1, "pool": "demand"},
        {"jst_date": d, "event": "pr", "asin": NEW1, "pool": "demand"},
        {"jst_date": d, "event": "pick_drops", "drops": [{"asin": NEW1, "pool": "demand", "reason": "deferred"}]},
        {"jst_date": "2026-10-01", "event": "pr", "asin": OLD2, "pool": "demand"}]
    text = "\n".join(wl.funnel_lines(rows, NOW))
    assert "| 需要 | 新しい | 2 | 1 | 0 | 1 | 0 | 0 | 0 |" in text
    assert "| 売れ筋 | 古い | 1 | 0 | 0 | 0 | 0 | 1 | 0 |" in text
    # 外れた理由の記録が無いうちは表を出さない (半端な割合を見せない)
    assert wl.funnel_lines([rows[2]], NOW) == []


def test_third_party_collection_reads_the_window(tmp_path, monkeypatch):
    _window(tmp_path, [(NEW1, "demand"), (OLD1, "demand")], [NEW2])
    monkeypatch.chdir(tmp_path)
    assert tps._intent_new_asins() == {NEW1, NEW2}


@pytest.mark.parametrize("seed", range(3))
def test_ranking_high_price_first_within_new_and_old(seed, monkeypatch):
    """新しさが先、その中で 5,000 円以上が先 (K 2027-01-02)。"""
    monkeypatch.setattr(article_pick.candidate_priority, "price_first", lambda a: a in {NEW2, OLD2})
    got = article_pick.select_candidates([], set(), [OLD1, NEW1, OLD2, NEW2], [], [], str(seed),
                                         recent_character_counts={})
    assert [o["asin"] for o in got] == [NEW2, NEW1, OLD2, OLD1]
