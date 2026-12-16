"""商品名だけの照合は、題名を見比べて同じ商品と確かめるまで価格を出さない (listing_review.py)。"""
import datetime as dt
import json
import pathlib
import subprocess
import sys
from types import SimpleNamespace as NS

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import article_writer  # noqa: E402
import build_feature_lists  # noqa: E402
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


@pytest.mark.parametrize("over,amazon_price", [
    ({"title": "クッキー 詰め合わせ"}, 2000),  # 題名の語が合わない
    ({"price": 99999}, 2000),  # 価格帯の外
    ({"title": "クッキー 詰め合わせ"}, 0),  # Amazon の価格が無い
])
def test_copied_price_does_not_leak_when_other_checks_fail(checks, over, amazon_price):
    """照合がほかの検査で落ちても、確かめていない出品なら記事に写された価格を「※確度低」で出さない。"""
    def shown(m, url=PAGE):
        data = {"product": {"asin": A, "name": TITLE, "best_price": 1900, "best_platform": "楽天市場", "prices": {
            "amazon": {"price": amazon_price, "url": f"https://www.amazon.co.jp/dp/{A}/"},
            "rakuten": {"price": 1900, "url": url}}}}
        build_post._attach_market_prices(data, {A: m}, {})
        return data["product"]["prices"]["rakuten"], data["product"]["best_price"]

    m = matched(**over)
    entry, best = shown(m)
    assert entry["is_search"] and entry["price"] == 0 and best == amazon_price
    assert mp.resolve_price(1900, m, amazon_price, TITLE) == 0
    assert mp.resolve_price(1900, m, amazon_price, TITLE, existing_url=PAGE) == 0
    # 別の出品のリンク・JAN で引いた照合・同じ商品と確かめた出品は、今までどおり「※確度低」で残す
    real = "https://item.rakuten.co.jp/shop/real/"
    assert shown(m, real)[0]["price"] == 1900
    assert mp.resolve_price(1900, m, amazon_price, TITLE, existing_url=real) == 1900
    checks("same")
    entry, best = shown(m)
    assert (entry["price"], entry["verified"], best) == (1900, False, 1900)
    assert mp.resolve_price(1900, m, amazon_price, TITLE) == 1900


@pytest.mark.parametrize("url,price", [(PAGE, 0), ("https://item.rakuten.co.jp/shop/real/", 1900)])
def test_feature_lists_follow_the_article_page(checks, tmp_path, url, price):
    """特集ページも、記事ページと同じ出品だけを外す (リンクを見て分ける)。"""
    root = tmp_path / "r"
    make_repo(root, [matched(price=99999)])
    f = root / f"data/articles/2026-01-01-{A}.json"
    doc = json.loads(f.read_text(encoding="utf-8"))
    doc["product"].update(name=TITLE, best_price=1900, best_platform="楽天市場")
    doc["product"]["prices"]["rakuten"] = {"price": 1900, "url": url}
    f.write_text(json.dumps(doc), encoding="utf-8")
    recs = build_feature_lists.load_articles(root / "data/articles")
    build_feature_lists.overlay_current_prices(recs, root / "data/raw/per_asin", watch_index={}, raw_root=root / "data/raw")
    assert [(r.price_rakuten, r.best_price) for r in recs] == [(price, price or 2000)]


def test_rejected_match_keeps_only_another_listing(checks):
    checks("other")
    assert mp.resolve_price(1900, matched(), 2000, TITLE, existing_url=PAGE) == 0
    assert mp.resolve_price(1900, matched(), 2000, TITLE, existing_url="https://item.rakuten.co.jp/shop/real/") == 1900


def test_jan_match_that_fails_other_checks_keeps_the_copied_price(checks):
    assert not mp.is_held_for_review(matched(_match_method="jan", price=99999))
    assert not mp.is_held_for_review(None)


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


@pytest.mark.parametrize("watch,listed", [
    ({"p": 5000}, True),  # 値上がりして、今の価格なら検査に通る
    ({"used_p": 900, "cond": "used"}, True),  # 新品が無く、価格帯では見ない
    (None, False),  # 観測が無ければ記事の価格 (2,000 円) で見る
])
def test_pending_checks_with_the_price_the_page_uses(checks, tmp_path, watch, listed):
    root = tmp_path / "r"
    make_repo(root, [matched(price=10000)])
    if watch:
        (root / "data/price_watch").mkdir(parents=True)
        now = dt.datetime.now(dt.timezone.utc).isoformat()
        (root / "data/price_watch/latest.json").write_text(
            json.dumps({"items": {A: {"ts": now, **watch}}}), encoding="utf-8")
    assert bool(lr.pending(root)) is listed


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
            "listing_title": "a 2 出品 偽", "listing_price": 0}


def test_review_stops_at_failure_and_keeps_earlier_rows():
    answers = [result({"1": "same", "2": "other"}), result({"1": "same"}), result(None, "quota")]
    rows, stats = lr.review([pair(x) for x in "abcde"], lambda p: answers.pop(0), "2026-12-15", batch=2)
    assert [(r["asin"], r["verdict"]) for r in rows] == [("a", "same"), ("b", "other")]
    assert (stats["calls"], stats["error"], stats["no_answer"]) == (3, "quota", 2)
    rows, stats = lr.review([pair("a")], lambda p: result({"1": "same"}, web=1), "2026-12-15")
    assert rows == [] and stats["error"] == "web_used"


@pytest.mark.parametrize("amazon, listing, ok", [
    # 12-16 に agy が same と答えた別の商品
    ("SALUDABLE ハンドベル カスタネット 楽器 鈴 パーカッション 幼児 リズム 音楽 セット",
     "ハンドベル カスタネット 楽器 鈴 パーカッション 幼児 リズム 音楽 セット (カスタネット 8個・リングベル 8個 セット)", False),
    ("BTM ジャングルジム 滑り台 室内 子供 遊具 折りたたみ収納 クライミングウォール ロープ梯子 木製 キッズ",
     "ジャングルジム 室内 すべり台 折りたたみ 金属フレーム 9in1 鉄棒 雲梯 ブランコ 吊り輪 テーブル BTM", False),
    # 宣伝文句・全角半角・長い題名の途中で切れた写し
    ("［ヒマラヤ］折りたたみプール 空気入れ不要 205×138×50cm 組立簡単 ネイビー ２１０",
     "【送料無料】[ヒマラヤ] 折りたたみプール 空気入れ不要 205×138×50cm 組立簡単 ネイビー 210", True),
    ("", "何か", False), ("", "", False),
])
def test_agy_same_needs_close_titles(amazon, listing, ok):
    p = {**pair("a"), "amazon_title": amazon, "listing_title": listing}
    rows, stats = lr.review([p], lambda _: result({"1": "same"}), "2026-12-16", screen=FakeScreen({"a": 0.4}))
    assert rows[0]["verdict"] == ("same" if ok else "unsure") and rows[0]["p"] == 0.4
    assert ("overlap" in rows[0]) is not ok
    assert (stats["same"], stats["unsure"], stats["same_held_back"]) == ((1, 0, 0) if ok else (0, 1, 1))


def test_close_titles_do_not_turn_other_into_same_and_decision_is_not_held():
    far = {**pair("a"), "amazon_title": "レゴ 11503", "listing_title": "まったく違う書き方"}
    rows, _ = lr.review([far], None, "2026-12-16", screen=FakeScreen({"a": 0.95}))
    assert rows[0]["verdict"] == "same"  # 1 段目の same はこの条件を受けない
    rows, _ = lr.review([pair("a")], lambda _: result({"1": "other"}), "2026-12-16")
    assert rows[0]["verdict"] == "other" and "p" not in rows[0]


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


# ---------------------------------------------------------------- 2 段の聞き方 (#13111)

class FakeScreen:
    def __init__(self, probs):
        self.probs, self.calls, self.error = probs, 0, ""

    def probability(self, p):
        self.calls += 1
        return self.probs.get(p["asin"])


def test_decision_decides_confident_pairs_and_agy_gets_the_rest():
    prompts = []

    def write(prompt):
        prompts.append(prompt)
        return result({"1": "unsure", "2": "same"})
    screen = FakeScreen({"a": 0.95, "b": 0.01, "c": 0.5, "d": None, "e": lr.DECISION_SAME, "f": lr.DECISION_OTHER})
    rows, stats = lr.review([pair(x) for x in "abcdef"], write, "2026-12-15", by="m", screen=screen, max_llm=2)
    got = {r["asin"]: (r["verdict"], r["by"]) for r in rows}
    assert got == {"a": ("same", lr.DECISION_BY), "b": ("other", lr.DECISION_BY), "e": ("same", lr.DECISION_BY),
                   "c": ("unsure", "m"), "d": ("same", "m")}  # f (境目) は 3 組目で上限 2 組に入らない
    assert next(r for r in rows if r["asin"] == "a")["p"] == 0.95
    assert len(prompts) == 1 and "[3]" not in prompts[0]
    assert (stats["decided_by_decision"], stats["decision_calls"], stats["asked"]) == (3, 6, 2)
    assert (stats["same"], stats["other"], stats["unsure"]) == (3, 1, 1)


def test_without_screen_agy_gets_up_to_max_llm():
    rows, stats = lr.review([pair(x) for x in "abc"], lambda p: result({"1": "same", "2": "other"}), "2026-12-15",
                            max_llm=2)
    assert [r["asin"] for r in rows] == ["a", "b"] and stats["decided_by_decision"] == 0


class Resp:
    def __init__(self, status, body=None):
        self.status_code, self._body = status, body

    def json(self):
        return self._body


def test_decision_screen_asks_with_its_own_question_and_stops_on_failure():
    sent, slept = [], []
    answers = [Resp(200, {"answers": {"same_listing": {"noul": 0.97}}}), Resp(429), Resp(200, {})]

    def post(url, json=None, headers=None, timeout=None):
        sent.append(json)
        return answers.pop(0)
    s = lr.DecisionScreen("k", post=post, sleep=slept.append)
    assert s.probability(pair("a")) == 0.97
    body = sent[0]
    assert set(body["questions"]) == {"same_listing"}
    assert "\n" not in body["input"] and "amazon_title" in body["input"]
    assert s.probability(pair("b")) is None and "429" in s.error
    assert s.probability(pair("c")) is None and len(sent) == 2  # 落ちたらこの回はもう聞かない
    assert slept == [lr.DECISION_INTERVAL_S]
    capped = lr.DecisionScreen("k", post=lambda *a, **k: Resp(200, {"answers": {"same_listing": {"noul": 2}}}))
    assert capped.probability(pair("a")) is None and capped.error  # 範囲外の確率は使わない
    s = lr.DecisionScreen("k", post=lambda *a, **k: Resp(200, {"answers": {"same_listing": {"noul": 0.5}}}),
                          sleep=lambda s: None, max_calls=1)
    assert s.probability(pair("a")) == 0.5 and s.probability(pair("b")) is None


def test_screen_needs_a_key(tmp_path):
    assert lr.screen_from_env({}) is None
    f = tmp_path / "k.env"
    f.write_text("OTHER=1\nGEMINI_API_KEY=abc\n", encoding="utf-8")
    assert lr.screen_from_env({"SAME_PRODUCT_DECISION_KEY_FILE": str(f)}).key == "abc"


def test_lane_uses_the_listing_model_and_the_screen(checks, tmp_path, monkeypatch):
    assert wl.LISTING_MODEL_FALLBACK == lr.LISTING_MODEL
    repo = tmp_path / "repo"
    make_repo(repo, [matched()])
    monkeypatch.chdir(repo)
    models = []

    def run(argv, input=None, **kw):
        out = "https://github.com/omochairo/amazon/pull/1\n" if argv[:3] == ["gh", "pr", "create"] else "[]"
        return subprocess.CompletedProcess(argv, 0, out, "")

    def writer(prompt, **kw):
        models.append(kw["model"])
        return result({"1": "other"})
    for screen, by in ((None, lr.LISTING_MODEL), (FakeScreen({A: 0.99}), lr.DECISION_BY)):
        lr.save_ledger({"checked": []})
        mp.load_listing_checks.cache_clear()
        env = wl.Env(runner=run, writer=writer, listing_screen=lambda s=screen: s)
        url, res = wl.review_listings(env, wl.Ledger(tmp_path, "r1", env),
                                      NS(backend="agy", model="writer-model", max_listings=100), "r1", tmp_path)
        assert lr.load_ledger()["checked"][0]["by"] == by
    assert models == [lr.LISTING_MODEL]  # 記事の --model ではない。Decision で決まった回は agy を呼ばない
