"""同じ点の商品を並べる決まり (navi-brain#298)。"""
from __future__ import annotations

import json
import re
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import build_category_hubs as bch  # noqa: E402
import build_feature_lists as bfl  # noqa: E402
import hub_order  # noqa: E402

CLOSING = date(2026, 11, 30)


def rec(asin="B000000001", score=92, price=1000, tier=0, voice=False):
    return SimpleNamespace(asin=asin, ivs_100=score, best_price=price, view_tier=tier, has_voice=voice)


def test_order_inside_the_same_score():
    cheap = rec("CHEAP", price=500)
    voiced = rec("VOICED", price=3000, voice=True)
    seen = rec("SEEN", price=8000, tier=2)
    seen_voiced = rec("SEENVOICED", price=9000, tier=2, voice=True)
    got = sorted([cheap, voiced, seen, seen_voiced], key=hub_order.rank_key)
    assert [r.asin for r in got] == ["SEENVOICED", "SEEN", "VOICED", "CHEAP"]


def test_product_without_any_price_goes_last_in_the_same_score():
    """どの店でも買えない品を、よく見られているからと上に出さない。"""
    gone = rec("GONE", price=None, tier=4, voice=True)
    assert [r.asin for r in sorted([gone, rec("PLAIN")], key=hub_order.rank_key)] == ["PLAIN", "GONE"]


def test_score_always_comes_first():
    low = rec("LOW", score=88, tier=4, voice=True, price=100)
    high = rec("HIGH", score=92, price=90000)
    assert sorted([low, high], key=hub_order.rank_key)[0].asin == "HIGH"


def test_plain_record_falls_back_to_price():
    """annotate をかけていない record (テスト・別の経路) は、今までどおり安い順。価格が無い品は最後。"""
    a, b, c = (SimpleNamespace(asin=n, ivs_100=92, best_price=p) for n, p in (("A", 3000), ("B", 1000), ("C", None)))
    assert [r.asin for r in sorted([a, c, b], key=hub_order.rank_key)] == ["B", "A", "C"]


@pytest.mark.parametrize("today, closing", [
    (date(2026, 12, 27), date(2026, 11, 30)),
    (date(2027, 1, 4), date(2026, 11, 30)),   # 5 日までは前の締め日のまま
    (date(2027, 1, 5), date(2026, 12, 31)),
    (date(2027, 3, 1), date(2027, 1, 31)),
    (date(2027, 3, 5), date(2027, 2, 28)),
])
def test_closing_date_moves_once_a_month(today, closing):
    assert hub_order.closing_date(today) == closing


@pytest.mark.parametrize("score, born, tier", [
    (0, None, 0),
    (0.9, None, 1),              # 90 日で 0.9 = 1 日 0.01
    (4.5, None, 2),
    (22.5, None, 3),
    (90, None, 4),
    (0, date(2026, 11, 2), 0),   # 締め日のちょうど 28 日前は新しい品ではない
    (0, date(2026, 11, 3), 3),
    (0, date(2026, 12, 20), 3),  # 締め日より後に出た品
    (300, date(2026, 11, 20), 4),
    (28, date(2026, 11, 2), 3),  # 出ていた 29 日で割る
])
def test_view_tier(score, born, tier):
    assert hub_order.view_tier(score, born, CLOSING) == tier


def _site(tmp_path: Path):
    art, voi = tmp_path / "articles", tmp_path / "voices"
    art.mkdir(), voi.mkdir()
    for name in ("2026-06-01-B000000001", "2026-12-10-B000000002", "2026-12-10-B000000003", "2026-06-01-B000000004"):
        (art / f"{name}.json").write_text("{}", encoding="utf-8")
    (art / "2026-06-01-B000000001.quality.json").write_text("{}", encoding="utf-8")
    voice = {"asin": "B000000004", "show_until": "2027-06-01", "good": [{"text": "x", "count": 1, "where": "y"}]}
    (voi / "B000000004.json").write_text(json.dumps(voice), encoding="utf-8")
    (voi / "B000000001.json").write_text(json.dumps({**voice, "show_until": "2026-12-01"}), encoding="utf-8")
    row = lambda a, d, i, c=0: json.dumps(  # noqa: E731
        {"page": f"https://navi.omcha.jp/products/{a.lower()}/", "date": d, "impressions": i, "clicks": c})
    (tmp_path / "views.jsonl").write_text("\n".join([
        row("B000000001", "2026-11-30", 100, 10),
        row("B000000001", "2026-12-01", 99999),          # 締め日の後は数えない
        row("B000000001", "2026-08-01", 99999),          # 90 日より前も数えない
        row("B000000003", "2026-07-01", 1),              # 前から検索に出ている = 書き直した記事
        '{"page": "https://navi.omcha.jp/tamagotchi-toys/", "date": "2026-11-01", "impressions": 5, "clicks": 0}',
        "壊れた行",
    ]) + "\n", encoding="utf-8")
    recs = [bfl.ArticleRecord(asin=f"B00000000{n}", slug="s", name="n", image=None, ivs_score=4.6, ivs_100=92,
                              best_price=1000, best_platform=None, amazon_url=None) for n in (1, 2, 3, 4)]
    return art, voi, tmp_path / "views.jsonl", recs


def test_annotate(tmp_path):
    art, voi, views, recs = _site(tmp_path)
    assert hub_order.annotate(recs, art, today=date(2026, 12, 27), voices_dir=voi, views_path=views) is True
    # 1: よく見られている / 2: 新しい品 / 3: 書き直した記事は新しい品にしない / 4: 声だけ
    assert [r.view_tier for r in recs] == [4, 3, 0, 0]
    # 載せる期限を過ぎた声は数えない (商品ページにも出ていない)
    assert [r.has_voice for r in recs] == [False, False, False, True]


def _line(day, page="https://navi.omcha.jp/products/b000000001/", **kw):
    return json.dumps({"page": page, "date": day, "impressions": 200, "clicks": 0, **kw}) + "\n"


@pytest.mark.parametrize("make", [
    lambda p: p.unlink(),
    lambda p: p.write_text(_line("2026-09-01"), encoding="utf-8"),                                  # 止まってから長い
    lambda p: p.write_text(_line("2026-11-30", page="https://navi.omcha.jp/"), encoding="utf-8"),   # 商品ページの行が無い
])
def test_without_search_data(tmp_path, caplog, make):
    """検索データが無い・古すぎるときは「声 → 安い」。新しい品も持ち上げず、警告を出す。"""
    art, voi, views, recs = _site(tmp_path)
    make(views)
    assert hub_order.annotate(recs, art, today=date(2026, 12, 27), voices_dir=voi, views_path=views) is False
    assert [r.view_tier for r in recs] == [0, 0, 0, 0]
    assert recs[3].has_voice
    assert "検索データ" in caplog.text


def test_broken_rows_do_not_stop_the_build(tmp_path):
    """配信ビルドの中で読むので、壊れた行は飛ばして続ける。"""
    art, voi, views, recs = _site(tmp_path)
    bad = _line("2026-11-xx") + _line("") + _line(None) + _line("2026-11-29", impressions="abc") + '[1]\n"x"\n'
    views.write_bytes(views.read_bytes() + bad.encode() + b"\xff\xfe\x00\n")
    assert hub_order.annotate(recs, art, today=date(2026, 12, 27), voices_dir=voi, views_path=views) is True
    assert [r.view_tier for r in recs] == [4, 3, 0, 0]


@pytest.mark.parametrize("last, closing", [
    ("2026-12-31", date(2026, 12, 31)),
    ("2026-12-28", date(2026, 12, 31)),   # 3 日までの遅れは届いているとみなす
    ("2026-12-27", date(2026, 11, 30)),   # 届いていなければ、先月の締め日のまま
    ("2026-11-10", date(2026, 10, 31)),
    ("2026-10-27", None),
])
def test_stopped_data_keeps_the_previous_closing(last, closing):
    assert hub_order.usable_closing([("B000000001", last, 1.0)], date(2027, 1, 5)) == closing


def test_every_page_builder_annotates():
    """rank_key を使って組み立てるスクリプトは annotate も呼ぶ (忘れると、黙って安い順に戻る)。"""
    for name in ("build_category_hubs", "build_feature_lists", "ip_hubs", "genre_hub_candidates"):
        src = (SCRIPTS / f"{name}.py").read_text(encoding="utf-8")
        assert "hub_order.rank_key" in src and "hub_order.annotate(" in src, name


def test_other_articles_dir_reads_nothing(tmp_path, monkeypatch):
    """別の場所の記事では、手元に残った検索データを読まない。"""
    art, _voi, _views, recs = _site(tmp_path)
    monkeypatch.setattr(hub_order, "read_views", lambda *a: pytest.fail("読んではいけない"))
    assert hub_order.annotate(recs, art) is False


def test_tier_is_never_written_out():
    """段は検索の実績から作った値なので、公開される JSON に出さない。"""
    r = bfl.ArticleRecord(asin="B000000001", slug="s", name="n", image=None, ivs_score=4.6, ivs_100=92,
                          best_price=1000, best_platform=None, amazon_url=None, view_tier=4, has_voice=True)
    out = json.dumps([bfl._record_to_payload_common(r, 1), bch._compare_entry(r, 36), bch._lineup_entry(r, 36)])
    assert "tier" not in out and "voice" not in out


def test_the_rule_lives_in_one_place():
    """点の次に値段で並べる式を、hub_order の外に書かない (navi-brain#298: 7 ファイルに散っていた)。"""
    pat = re.compile(r"ivs_100 or 0\)+\s*,[^\n]{0,40}best_price")
    found = [p.name for p in sorted(SCRIPTS.glob("*.py")) if p.name != "hub_order.py" and pat.search(p.read_text(encoding="utf-8"))]
    assert not found, f"hub_order.rank_key を使う: {found}"


def test_build_reads_the_search_data():
    """配信ビルドが検索データを取り込んでいる (外れると、警告だけで並びが変わる)。"""
    ci = (SCRIPTS.parent / ".gitlab-ci.yml").read_text(encoding="utf-8")
    assert hub_order.VIEWS_PATH.relative_to(hub_order.REPO_ROOT).as_posix() in ci
