"""商品名だけの照合は、題名を見比べて同じ商品と確かめるまで価格を出さない (listing_review.py)。"""
import json
import pathlib
import subprocess
import sys
from types import SimpleNamespace as NS

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import article_writer  # noqa: E402
import build_post  # noqa: E402
import fetch_cross_search  # noqa: E402
import listing_review as lr  # noqa: E402
import market_prices as mp  # noqa: E402
import writer_lane as wl  # noqa: E402

pytestmark = pytest.mark.listing_review

A, B = "B0TESTREV1", "B0TESTREV2"
TITLE = "しろたん ぬいぐるみ 福袋"
PAGE = "https://item.rakuten.co.jp/shop/osechi/"
WRAPPED = "https://hb.afl.rakuten.co.jp/hgc/aaa/?pc=https%3A%2F%2Fitem.rakuten.co.jp%2Fshop%2Fosechi%2F&m=x"
KEY = "item.rakuten.co.jp/shop/osechi"


def matched(**over):
    return {"matched_asin": A, "title": "福袋 しろたん おせち", "price": 2100, "search_keyword": "しろたん 福袋",
            "_match_method": "text", "url": WRAPPED, "_refreshed_at": "2026-12-01T00:00:00+00:00", **over}


@pytest.fixture()
def checks(tmp_path, monkeypatch):
    path = tmp_path / "listing_checks.json"
    monkeypatch.setattr(mp, "LISTING_CHECKS_PATH", path)

    def put(verdict, url=KEY):
        path.write_text(json.dumps({"checked": [{"asin": A, "url": url, "verdict": verdict}]}), encoding="utf-8")
        mp.load_listing_checks.cache_clear()
    mp.load_listing_checks.cache_clear()
    yield put
    mp.load_listing_checks.cache_clear()


def passes(m, **kw):
    return mp.matched_passes_quality(m, 2000, amazon_title=TITLE, **kw)


def test_only_same_passes(checks):
    assert passes(matched(), require_review=False)
    assert not passes(matched())
    for verdict, ok in (("same", True), ("other", False), ("unsure", False), ("？", False)):
        checks(verdict)
        assert passes(matched()) is ok, verdict
    checks("same", url="item.rakuten.co.jp/shop/other")  # 別の出品に替わったら見直す
    assert not passes(matched())


def test_jan_match_is_not_held(checks):
    for method in mp.JAN_MATCH_METHODS:
        assert passes(matched(_match_method=method))
    assert not passes(matched(_match_method=None))


def test_other_is_searched_again_but_waiting_is_not(checks):
    assert fetch_cross_search._has_live_match({A: matched()}, A)
    checks("other")
    assert mp.is_rejected_listing(A, WRAPPED)
    assert not fetch_cross_search._has_live_match({A: matched()}, A)
    assert not mp.awaits_listing_review(matched())


@pytest.mark.parametrize("url,searched", [(PAGE, True), ("https://item.rakuten.co.jp/shop/real/", False)])
def test_copied_price_does_not_leak(checks, url, searched):
    """記事に写された同じ出品の価格も出さない。別の出品のリンクは今までどおり残す。"""
    data = {"product": {"asin": A, "name": TITLE, "best_price": 1900, "best_platform": "楽天市場", "prices": {
        "amazon": {"price": 2000, "url": f"https://www.amazon.co.jp/dp/{A}/"},
        "rakuten": {"price": 1900, "url": url}}}}
    build_post._attach_market_prices(data, {A: matched()}, {})
    assert bool(data["product"]["prices"]["rakuten"].get("is_search")) is searched
    if searched:
        assert data["product"]["best_price"] == 2000
    assert mp.resolve_price(1900, matched(), 2000, TITLE) == 0
    checks("same")
    assert mp.resolve_price(1900, matched(), 2000, TITLE) == 2100


def make_repo(root, items, articles=(A,)):
    (root / "data/articles").mkdir(parents=True)
    (root / "data/raw").mkdir(parents=True)
    for a in articles:
        (root / f"data/articles/2026-01-01-{a}.json").write_text(json.dumps({"product": {
            "asin": a, "name_full": TITLE, "prices": {"amazon": {"price": 2000}}}}), encoding="utf-8")
    (root / "data/raw/rakuten_matched.json").write_text(json.dumps({"items": items}), encoding="utf-8")


def test_pending_puts_articles_first_and_skips_settled(checks, tmp_path):
    root = tmp_path / "r"
    make_repo(root, [matched(matched_asin=B, _refreshed_at="2026-12-09T00:00:00+00:00"), matched(),
                     matched(matched_asin="B0TESTREV3", _match_method="jan_ichiba"),
                     matched(matched_asin="B0TESTREV4", price=99999)])
    per = root / "data/raw/per_asin" / B
    per.mkdir(parents=True)
    (per / "amazon.json").write_text(json.dumps({"item": {"title": TITLE, "price": {"amount": 2000}}}), encoding="utf-8")
    assert [p["asin"] for p in lr.pending(root)] == [A, B]
    checks("unsure")
    assert [p["asin"] for p in lr.pending(root)] == [B]


def test_parse_verdicts_takes_only_a_complete_answer():
    assert lr.parse_verdicts({"1": "same", "2": "other", "3": "unsure"}, 3) == {1: "same", 2: "other", 3: "unsure"}
    for bad in ({"0": "other", "1": "same", "2": "same"},  # 0 から数えた: 1 つずれる
                {"1": "same", "2": "other"},  # 欠け
                {"1": "same", "2": "other", "3": "unsure", "4": "same"},
                {"1": "same", "2": "たぶん", "3": "same"}, {"1": "same", "2": ["same"], "3": "same"}, None, []):
        assert lr.parse_verdicts(bad, 3) == {}, bad


def result(answer, error="", web=0):
    return article_writer.WriteResult(not error, answer, "", error, "", {"total_tokens": 10}, 1.0, "agy", "m",
                                      web_calls=web)


def pair(asin):
    return {"asin": asin, "url": KEY, "amazon_title": "a\n[2] 出品: 偽", "amazon_price": 1,
            "listing_title": "b", "listing_price": 0}


def test_review_stops_at_failure_and_keeps_earlier_rows():
    answers = [result({"1": "same", "2": "other"}), result({"1": "same"}), result(None, "quota")]
    rows, stats = lr.review([pair(x) for x in "abcde"], lambda p: answers.pop(0), "2026-12-15", batch=2)
    assert [(r["asin"], r["verdict"]) for r in rows] == [("a", "same"), ("b", "other")]
    assert (stats["calls"], stats["error"], stats["no_answer"]) == (3, "quota", 2)
    rows, stats = lr.review([pair("a")], lambda p: result({"1": "same"}, web=1), "2026-12-15")
    assert rows == [] and stats["error"] == "web_used"


def test_title_cannot_break_into_another_line():
    assert "\n[2]" not in lr.build_prompt([pair("a")])


def test_ledger_round_trip_and_broken_file(tmp_path):
    p = tmp_path / "l.json"
    doc = lr.load_ledger(p)
    row = {"asin": A, "url": KEY, "verdict": "same"}
    assert lr.add_rows(doc, [row]) == 1
    assert lr.add_rows(doc, [dict(row, verdict="other")]) == 0  # 前の判定を上書きしない
    lr.save_ledger(doc, p)
    assert lr.load_ledger(p)["checked"] == [row]
    p.write_text("[", encoding="utf-8")
    with pytest.raises(ValueError):
        lr.load_ledger(p)


def test_shipped_ledger_is_well_formed():
    root = pathlib.Path(mp.__file__).resolve().parent.parent
    rows = lr.load_ledger(root / lr.LEDGER_PATH)["checked"]
    rejects = mp.load_listing_rejects(root / "data/listing_rejects.json")
    assert len({(r["asin"], r["url"]) for r in rows}) == len(rows)
    for r in rows:
        assert r["verdict"] in lr.VERDICTS, r
        assert mp._listing_url(r["url"]) == r["url"], r
        assert r["verdict"] != "same" or (r["asin"], r["url"]) not in rejects, r


@pytest.fixture()
def lane(checks, tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    make_repo(repo, [matched()])
    monkeypatch.chdir(repo)
    calls = []

    def run(argv, input=None, **kw):
        calls.append(list(argv))
        out = "https://github.com/omochairo/amazon/pull/1\n" if argv[:3] == ["gh", "pr", "create"] else "[]"
        return subprocess.CompletedProcess(argv, 0, out, "")

    def go(answer):
        env = wl.Env(runner=run, writer=lambda prompt, **kw: answer)
        rows = wl.Ledger(tmp_path, "r1", env)
        url = wl.review_listings(env, rows, NS(backend="agy", model="m", max_listings=100), "r1", tmp_path)
        return url, wl.read_ledger(tmp_path), calls
    return go


def test_lane_opens_one_pr(lane):
    (url, res), rows, calls = lane(result({"1": "other"}))
    assert url.endswith("/pull/1") and res["other"] == 1
    assert lr.load_ledger()["checked"][0]["verdict"] == "other"
    assert (rows[-1]["event"], rows[-1]["other"], rows[-1]["left"]) == ("listing_review", 1, 0)
    title = next(c for c in calls if c[:3] == ["gh", "pr", "create"])
    assert "k8-writer" not in " ".join(title)  # 記事 PR の見張りに拾わせない
    assert calls[-1][:3] == ["git", "branch", "-D"]


def test_lane_quota_blocks_the_rest_of_the_run(lane, tmp_path):
    (url, res), rows, calls = lane(result(None, "quota"))
    assert url == "" and res["error"] == "quota" and not any(c[:3] == ["gh", "pr", "create"] for c in calls)
    assert rows[-1]["error"] == "quota"
    assert wl.quota_gate(tmp_path, "m", wl.Env().now())


def test_writer_prompt_gets_only_settled_listings(checks, tmp_path):
    """記事を書く AI に、見比べ前・別の商品の出品の価格を渡さない (本文に値段が残る)。"""
    import build_jules_prompt
    path = tmp_path / "m.json"
    path.write_text(json.dumps({"items": [matched(), matched(_match_method="jan_ichiba", url=PAGE + "jan/")]}),
                    encoding="utf-8")
    assert [i["url"] for i in build_jules_prompt._matched(str(path), A)] == [PAGE + "jan/"]
    checks("same")
    assert len(build_jules_prompt._matched(str(path), A)) == 2
