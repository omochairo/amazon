"""navi-brain#279 R4 — エンゲージ投稿の反応 (#140) を書き手に返す部分。外部は叩かない。"""
from __future__ import annotations

import datetime as dt
import json
import pathlib
import sys

THIS_DIR = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(THIS_DIR.parent))

import _engagement_feedback as efb  # type: ignore[import-not-found]  # noqa: E402

TODAY = dt.date(2026, 12, 18)


def body(target, records, days=3):
    return ("## 表\n\n<!-- engagement-metrics-json\n"
            + json.dumps({"target_date": target, "days_ago": days, "records": records}, ensure_ascii=False)
            + "\n-->\n")


def rec(i, sub, views, likes, replies=0, ch="Threads", cat="daily"):
    return {"channel": ch, "id": "d%d" % i, "category": cat, "subcategory": sub, "text": "本文%d" % i,
            "metrics": {"表示": views, "いいね": likes, "返信": replies}}


def test_score_threads_per_view_and_bluesky_per_post():
    assert efb.post_score("Threads", {"表示": 200, "いいね": 1, "返信": 1}) == 15.0
    assert efb.post_score("Threads", {"表示": 0, "いいね": 1}) is None
    assert efb.post_score("Bluesky", {"いいね": 2, "返信": 1, "リポスト": 1}) == 5.0


def test_parse_keeps_day3_daily_news_and_later_wins():
    bodies = [body("2026-12-10", [rec(1, "vent", 100, 0), rec(2, "x", 1, 0, cat="article"),
                                  rec(3, "x", 1, 0, cat="diagram")]),
              body("2026-12-10", [rec(1, "vent", 100, 5)], days=7),
              body("2026-12-10", [rec(1, "vent", 100, 2)])]
    recs = efb.parse_records(bodies)
    assert [(r["subcategory"], r["metrics"]["いいね"]) for r in recs] == [("vent", 2)]


def test_allocate_keeps_floor_and_follows_scores():
    q = efb.allocate({"a": 10.0, "b": 0.0, "c": 0.0, "d": 0.0, "e": 0.0}, 10)
    assert q == {"a": 6, "b": 1, "c": 1, "d": 1, "e": 1}
    q = efb.allocate({"a": 0.0, "b": 0.0}, 5)
    assert sum(q.values()) == 5 and min(q.values()) >= 1


def _many(n_per_type, strong="worry"):
    out, i = [], 0
    for sub in efb.SUBS:
        for _ in range(n_per_type):
            i += 1
            out.append(rec(i, sub, 200, 3 if sub == strong else 0))
    return out


def test_summary_quota_only_with_enough_posts_and_examples():
    sm = efb.summarize(efb.parse_records([body("2026-12-15", _many(efb.MIN_N))]), TODAY, 10)
    th = sm["threads"]
    assert th["quota"]["worry"] == 6 and all(v >= 1 for v in th["quota"].values())
    assert th["examples"]["daily"]["top"][0]["type"] == "worry"
    assert th["examples"]["daily"]["low"] and "x" not in sm   # Bluesky の行が無ければ x は無し
    few = efb.summarize(efb.parse_records([body("2026-12-15", _many(efb.MIN_N - 1))]), TODAY, 10)
    assert few["threads"]["quota"] is None


def test_window_excludes_old_and_today():
    recs = efb.parse_records([body("2026-10-01", [rec(1, "vent", 100, 1)]),
                              body("2026-12-18", [rec(2, "vent", 100, 1)])])
    assert efb.summarize(recs, TODAY, 10) == {}


def test_prompt_lines():
    sm = efb.summarize(efb.parse_records([body("2026-12-15", _many(efb.MIN_N))]), TODAY, 10)
    text = "\n".join(efb.prompt_lines(sm, "daily", "threads"))
    assert "worry: 8 本" in text and "本数の目安" in text and "反応が多かった例" in text
    assert efb.prompt_lines(sm, "daily", "x") == [] and efb.prompt_lines({}, "news", "threads") == []


class Env:
    def __init__(self, pages):
        self.pages, self.calls = pages, 0

    def gh_json(self, args):
        self.calls += 1
        return self.pages.pop(0) if self.pages else []


def test_load_caches_and_dry_run_never_fetches(tmp_path):
    now = dt.datetime(2026, 12, 18, 1, 0, tzinfo=dt.timezone.utc)
    assert efb.load(Env([]), tmp_path, now, 10, fetch=False) == {}
    env = Env([[{"body": body("2026-12-15", _many(efb.MIN_N))}], []])
    first = efb.load(env, tmp_path, now, 10)
    assert first["threads"]["quota"] and env.calls == 2
    again = Env([])
    assert efb.load(again, tmp_path, now + dt.timedelta(hours=1), 10) == first and again.calls == 0
    assert efb.load(Env([]), tmp_path, now + dt.timedelta(days=3), 10, fetch=False) == first
    failing = Env([None])
    assert efb.load(failing, tmp_path, now + dt.timedelta(days=3), 10) == {}


def test_broken_blocks_do_not_drop_good_ones():
    bodies = ["<!-- engagement-metrics-json\n[]\n-->", "<!-- engagement-metrics-json\n"
              + json.dumps({"target_date": "2026-12-10", "days_ago": None, "records": []}) + "\n-->",
              "<!-- engagement-metrics-json\n" + json.dumps({"target_date": "2026-12-10", "records": 5}) + "\n-->",
              body("2026-12-10", [rec(1, "vent", 100, 1)])]
    assert len(efb.parse_records(bodies)) == 1


def test_broken_cache_is_refetched_and_empty_kinds_add_nothing(tmp_path):
    now = dt.datetime(2026, 12, 18, 1, 0, tzinfo=dt.timezone.utc)
    (tmp_path / efb.CACHE_NAME).write_text(json.dumps({"fetched_at": now.isoformat(), "batch": 10,
                                                       "summary": {"threads": "broken"}}), encoding="utf-8")
    assert efb.load(Env([]), tmp_path, now, 10, fetch=False) == {}
    sm = efb.load(Env([[{"body": body("2026-12-15", _many(efb.MIN_N))}], []]), tmp_path, now, 10)
    assert efb.prompt_lines(sm, "news", "threads") == []      # news の記録が無ければ節を出さない
    assert efb.prompt_lines({"threads": "broken"}, "daily", "threads") == []


def test_fetch_uses_since_window():
    seen = []

    class E:
        def gh_json(self, args):
            seen.append(args[1])
            return []
    efb.fetch_bodies(E(), dt.datetime(2026, 12, 18, tzinfo=dt.timezone.utc))
    assert "since=2026-10-27T00:00:00Z" in seen[0]
