"""先に確かめる商品ページの選び方 (scripts/page_priority.py・navi-brain#301)。"""
from __future__ import annotations

import json
import pathlib
import sys
from datetime import date, datetime, timedelta, timezone

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

import fetch_store_offers as fso  # noqa: E402
import page_priority as pp  # noqa: E402
import refresh_shop_prices as rsp  # noqa: E402

TODAY = date(2026, 12, 30)
A, B, C = "B0AAAAAAAA", "B0BBBBBBBB", "B0CCCCCCCC"


def _week(root, name, end="2026-12-27", **rows):
    root.mkdir(exist_ok=True)
    (root / f"{name}.json").write_text(json.dumps({"range": {"end": end}, **rows}), encoding="utf-8")


def _q(asin, query, impressions):
    return {"page": f"https://navi.omcha.jp/products/{asin.lower()}/", "query": query, "impressions": impressions}


def test_store_search_pages_orders_by_impressions(tmp_path):
    root = tmp_path / "g"
    _week(root, "2026-W51", "2026-12-20", by_combo=[_q(A, "剣 トイザラス", 5), _q(C, "剣 遊び方", 99)])
    _week(root, "2026-W52", by_combo=[_q(A, "剣 ﾄｲｻﾞﾗｽ", 5), _q(B, "棒 どこで売ってる", 8),
                                      {"page": "https://navi.omcha.jp/", "query": "在庫", "impressions": 50}])
    assert pp.store_search_pages(10, TODAY, root) == [A, B]
    assert pp.store_search_pages(1, TODAY, root) == [A]


def test_missing_broken_or_old_data_gives_nothing(tmp_path):
    root = tmp_path / "g"
    assert pp.store_search_pages(10, TODAY, root) == []
    root.mkdir()
    (root / "2026-W52.json").write_text("{", encoding="utf-8")
    assert pp.store_search_pages(10, TODAY, root) == []
    _week(root, "2026-W40", "2026-10-04", by_combo=[_q(A, "剣 在庫", 5)])
    assert pp.store_search_pages(10, TODAY, root) == []


NOW = datetime(2026, 12, 30, tzinfo=timezone.utc)


def _rec(days):
    return {"toysrus_rakuten": {"jan": "1", "checked_at": (NOW - timedelta(days=days)).isoformat()}}


def test_priority_pages_come_first_on_top_of_the_daily_count():
    targets = dict.fromkeys(["new", "old", "p_due", "p_fresh"], "1")
    records = {"old": _rec(20), "p_due": _rec(2.8), "p_fresh": _rec(1)}
    got = fso.pick(records, "toysrus_rakuten", targets, NOW, 2, 9, ["p_fresh", "p_due", "no_jan"])
    assert got == ["p_due", "new", "old"]
    assert fso.pick(records, "toysrus_rakuten", targets, NOW, 2, 9) == ["new", "old"]


def test_priority_is_capped_per_day():
    first = [f"p{i}" for i in range(fso.PRIORITY_PAGES)]
    got = fso.pick({}, "toysrus_rakuten", dict.fromkeys(first, "1"), NOW, 0, 9, first)
    assert got == first[:fso.PRIORITY_PAGES // fso.PRIORITY_AGE_DAYS]


def test_old_articles_are_checked_only_when_searched(tmp_path):
    arts, per = tmp_path / "a", tmp_path / "p"
    arts.mkdir()
    for asin in (A, B):
        (arts / f"2026-06-01-{asin}.json").write_text('{"date": "2026-06-01"}', encoding="utf-8")
        (per / asin).mkdir(parents=True)
        (per / asin / "amazon.json").write_text(json.dumps({"item": {"jan_code": "4582770023893"}}), encoding="utf-8")
    assert list(fso.collect_targets(arts, per, always=frozenset([A]))) == [A]


def _p(asin, clicks):
    return {"page": f"https://navi.omcha.jp/products/{asin.lower()}/", "clicks": clicks}


def test_growing_pages_need_enough_clicks(tmp_path):
    root = tmp_path / "g"
    _week(root, "2026-W51", "2026-12-20", by_page=[_p(A, 2), _p(B, 2)])
    _week(root, "2026-W52", by_page=[_p(A, 1), _p(C, 9)])
    assert pp.growing_pages(10, TODAY, root) == [C, A]


def test_merged_alternates_without_repeats():
    assert pp.merged(["a", "b", "c"], ["b", "d"]) == ["a", "b", "d", "c"]
    assert pp.merged([], []) == []


def _entry(days):
    return {"_refreshed_at": (NOW - timedelta(days=days)).isoformat(), "jan_code": "4582770023893",
            "itemCode": "s:1", "url": "https://item.rakuten.co.jp/s/1/"}


def test_growing_pages_are_refreshed_sooner():
    entries = {"old": _entry(9), "mid": _entry(4), "hot": _entry(2), "hot_fresh": _entry(1)}
    got = rsp.pick(entries, "rakuten", set(entries), NOW, 1, 6, ["hot", "hot_fresh", "gone"])
    assert got == ["hot", "old"]
    assert rsp.pick(entries, "rakuten", set(entries), NOW, 1, 6) == ["old"]
