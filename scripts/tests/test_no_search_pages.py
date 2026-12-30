"""検索にも読者にも出ていない商品ページの一覧 (navi-brain#301)。"""
import datetime as dt
import json
import pathlib

import pytest

import scripts.no_search_pages as n
from scripts.build_post import _frontmatter_meta

TODAY = dt.date(2026, 12, 30)
OLD, FRESH = dt.date(2026, 7, 1), dt.date(2026, 12, 1)
RANGE = {"start": "2026-08-28", "end": "2026-12-27"}


def _asin(i):
    return f"B0C{i:07d}"


def _files(tmp_path, dates, gsc, ga4):
    art = tmp_path / "articles"
    art.mkdir()
    for a, d in dates.items():
        (art / f"{d.isoformat()}-{a}.json").write_text("{}", encoding="utf-8")
        (art / f"{d.isoformat()}-{a}.quality.json").write_text("{}", encoding="utf-8")
    (tmp_path / "gsc.json").write_text(json.dumps({
        "range": RANGE, "totals": {"truncated_pages": False},
        "by_page": [{"page": f"https://navi.omcha.jp/products/{a.lower()}/", "impressions": i} for a, i in gsc.items()],
    }), encoding="utf-8")
    (tmp_path / "ga4.json").write_text(json.dumps({
        "range": RANGE, "navi_japan": {"by_page": [
            {"pagePath": f"/products/{a.lower()}/", "screenPageViews": v} for a, v in ga4.items()]},
    }), encoding="utf-8")
    return ["--gsc", str(tmp_path / "gsc.json"), "--ga4", str(tmp_path / "ga4.json"), "--articles", str(art),
            "--out", str(tmp_path / "out.json"), "--today", TODAY.isoformat()]


def _site(tmp_path):
    dates = {_asin(i): OLD for i in range(20)} | {_asin(90): FRESH}
    gsc = {_asin(i): 3 for i in range(15)}
    ga4 = {_asin(i): 1 for i in range(8)} | {_asin(16): 1}
    return _files(tmp_path, dates, gsc, ga4)


def test_only_pages_with_neither_search_nor_readers(tmp_path, monkeypatch):
    monkeypatch.setattr(n, "MAX_SHARE", 1)
    assert n.main(_site(tmp_path)) == 0
    # 15〜19 は検索に出ていない。16 は読者が来ている。90 は新しい記事
    assert n.load(tmp_path / "out.json") == {_asin(i) for i in (15, 17, 18, 19)}
    text = (tmp_path / "out.json").read_text(encoding="utf-8")
    assert set(json.loads(text)) == {"note", "asins"}


def test_page_comes_back_when_seen_and_dry_run_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(n, "MAX_SHARE", 1)
    out = tmp_path / "out.json"
    before = json.dumps({"asins": [_asin(16), _asin(17), _asin(90)]})
    out.write_text(before, encoding="utf-8")
    argv = _site(tmp_path)
    assert n.main([*argv, "--dry-run"]) == 0
    assert out.read_text(encoding="utf-8") == before
    assert n.main(argv) == 0
    assert _asin(17) in n.load(out)
    assert not {_asin(16), _asin(90)} & n.load(out)


def test_additions_are_capped_oldest_first():
    dates = {_asin(i): OLD + dt.timedelta(days=i % 5) for i in range(1000)}
    seen = {_asin(i) for i in range(600)}
    got, stat = n.judge(dates, seen, seen, set(), TODAY)
    assert len(got) == n.MAX_ADD and stat["waiting"] == 400 - n.MAX_ADD
    assert {dates[a] for a in got} == {OLD}
    # 全体の上限。既に入っているものは落とさない
    got, _ = n.judge(dates, seen, seen, {_asin(i) for i in range(600, 740)}, TODAY)
    assert len(got) == 150


@pytest.mark.parametrize("breaks", ["search", "readers", "no_japan", "short", "stale", "truncated"])
def test_missing_data_changes_nothing(tmp_path, breaks):
    argv = _site(tmp_path)
    g, a = (json.loads((tmp_path / f).read_text(encoding="utf-8")) for f in ("gsc.json", "ga4.json"))
    if breaks == "search":
        g["by_page"] = g["by_page"][:3]
    elif breaks == "readers":
        a["navi_japan"]["by_page"] = a["navi_japan"]["by_page"][:1]
    elif breaks == "no_japan":
        del a["navi_japan"]
    elif breaks == "short":
        g["range"] = {"start": "2026-12-01", "end": "2026-12-27"}
    elif breaks == "stale":
        a["range"] = {"start": "2026-06-01", "end": "2026-11-27"}
    else:
        g["totals"]["truncated_pages"] = True
    (tmp_path / "gsc.json").write_text(json.dumps(g), encoding="utf-8")
    (tmp_path / "ga4.json").write_text(json.dumps(a), encoding="utf-8")
    assert n.main(argv) == 1
    assert not (tmp_path / "out.json").exists()


def test_load_broken_or_missing(tmp_path):
    p = tmp_path / "x.json"
    assert n.load(p) == set()
    for text in ("{", "[]", '{"asins": null}'):
        p.write_text(text, encoding="utf-8")
        assert n.load(p) == set()


def test_front_matter():
    data = {"title": "T", "product": {"asin": "B0C0000001"}, "date": "2026-05-29T10:00:00+09:00"}

    def meta(asins):
        return _frontmatter_meta(data, "s", False, {}, pathlib.Path("x.json"), no_search_asins=asins)
    assert meta({"B0C0000001"})["noSearch"] is True
    assert "noSearch" not in meta({"B0C0000002"}) and "noSearch" not in meta(None)
