"""出典の探し直し (extra_source_search と記事レーンへの接続) のテスト。Web・gh は呼ばない。"""
from __future__ import annotations

import datetime as dt
import io
import json
import sys
import urllib.error
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import build_jules_prompt as bjp  # noqa: E402
import extra_source_search as es  # noqa: E402
import score_per_asin_info as sc  # noqa: E402
import source_status  # noqa: E402
import sourced_backlog as sb  # noqa: E402
import writer_lane as wl  # noqa: E402
from test_writer_lane import A1, A2, NOW, TODAY, Writer, article, events, lane, wresult  # noqa: E402,F401

ASIN = "B0TEST0001"
JST_NOW = dt.datetime(2026, 12, 27, 2, 30, tzinfo=dt.timezone(dt.timedelta(hours=9)))
E1, E2, K1 = "https://exa-one.example.com/a", "https://exa-two.example.net/b", "https://keen.example.org/c"


def results(*urls):
    return {"results": [{"url": u, "title": "ブリオ 33506"} for u in urls]}


class Post:
    """検索 API の偽物。社ごとに決めた結果 (例外なら投げる) を返し、呼び出しを記録する。"""

    def __init__(self, exa=(), keenable=()):
        self.answers = {"exa": exa, "keenable": keenable}
        self.calls = []

    def __call__(self, url, body, headers):
        name = "exa" if "exa.ai" in url else "keenable"
        self.calls.append((name, body, headers))
        a = self.answers[name]
        if isinstance(a, Exception):
            raise a
        return results(*a)


@pytest.fixture()
def repo(tmp_path, monkeypatch):
    d = tmp_path / "data" / "raw" / "per_asin" / ASIN
    d.mkdir(parents=True)
    (d / "amazon.json").write_text(json.dumps({"asin": ASIN, "fetched_at": "2026-12-01T00:00:00Z", "item": {
        "asin": ASIN, "title": "ブリオ レールウェイ 33506 トンネル", "seller": "Amazon.co.jp",
        "availability": "在庫あり。"}}), encoding="utf-8")
    (tmp_path / "data" / "raw" / "amazon.json").write_text('{"items": []}', encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sc, "prior_article_urls", lambda asin, *a, **k: ())
    monkeypatch.setattr(sc, "first_party_posts", lambda asin, *a, **k: [])
    monkeypatch.setattr(bjp, "rare_tokens", lambda asin: {"33506", "トンネル"})
    monkeypatch.setattr(bjp, "identifies_product", lambda hits: bool(hits))
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setenv(es.SOURCES_ENV, str(state / es.SOURCES_NAME))
    return tmp_path


def searcher(repo, post, limit=5, key="k", **kw):
    return es.Searcher(repo / "state", limit, JST_NOW, exa_key=key, post=post, sleep=lambda s: None, **kw)


def page(text, status="ok"):
    return SimpleNamespace(status=status, text=text, http=200, shop=False)


GOOD = "このページはブリオ レールウェイ 33506 トンネル の紹介です"


def run_search(repo, s, need=2, fetch=None, checked=None):
    env = SimpleNamespace(fetch=fetch or (lambda u, timeout=0: page(GOOD)), now=lambda: JST_NOW)
    ledger = wl.Ledger(repo / "state", "r", env)
    stats = {}
    checked = checked or (bjp.source_candidates(ASIN, no_web=True), {}, [], set())
    return wl.extra_search(env, ledger, s, ASIN, checked, need, stats), stats


# ---------------------------------------------------------------- 検索の順番と上限

def test_exa_enough_does_not_call_keenable_and_url_reaches_candidates(repo):
    post = Post(exa=[E1, E2], keenable=[K1])
    (cand, excerpts, citable, sites), stats = run_search(repo, searcher(repo, post))
    assert [c[0] for c in post.calls] == ["exa"]
    assert sorted(citable) == sorted([E1, E2]) and len(sites) == 2
    assert stats == {"extra_searched": 1, "extra_ok": 1}
    # プロンプトを組む側が読む候補にも、同じ URL が入る
    again = bjp.source_candidates(ASIN, no_web=True)
    assert {u for u, _ in again["third"]} == {E1, E2} == again["extra"]
    assert bjp.citable_urls(again, excerpts) == citable
    # Web を使える書き手向け (従来) の候補には足さない
    assert bjp.source_candidates(ASIN)["third"] == []


def test_page_paragraphs_reach_the_writer(repo, monkeypatch):
    """探し直しで開いたページも、短い抜粋でなく本文の段落が書き手に渡る。"""
    monkeypatch.setattr(bjp, "_catalog_token_df", lambda: {})
    para = "ブリオ レールウェイ 33506 トンネルは、線路の途中に置いて汽車をくぐらせて遊びます。" + "山の形の部品は木でできています。" * 2
    p = page(GOOD)
    p.blocks = (("ブリオ レールウェイ 33506 トンネル", 1), (para, 0))
    blocks = {}
    env = SimpleNamespace(fetch=lambda u, timeout=0: p, now=lambda: JST_NOW)
    checked = (bjp.source_candidates(ASIN, no_web=True), {}, [], set())
    _, excerpts, citable, _ = wl.extra_search(env, wl.Ledger(repo / "state", "r", env), searcher(repo, Post(exa=[E1, E2])),
                                              ASIN, checked, 2, {}, page_blocks=blocks)
    assert set(blocks) == {E1, E2} == set(citable)
    assert "汽車をくぐらせて遊びます" in bjp._sources_note(ASIN, no_web=True, excerpts=excerpts, page_blocks=blocks)


def test_keenable_fills_the_rest(repo):
    post = Post(exa=[E1], keenable=[E1, K1])
    (_, _, citable, sites), _ = run_search(repo, searcher(repo, post))
    assert [c[0] for c in post.calls] == ["exa", "keenable"]
    assert sorted(citable) == sorted([E1, K1]) and len(sites) == 2


def test_no_key_uses_only_keenable_then_exa_later(repo):
    post = Post(exa=[E1], keenable=[K1])
    s = searcher(repo, post, key="")
    run_search(repo, s)
    assert [c[0] for c in post.calls] == ["keenable"] and s.off == {"exa": "no_key"}
    assert searcher(repo, post, key="").engines_due(ASIN) == []
    # キーが入ったら、まだ引いていない Exa だけを引く
    s2 = searcher(repo, post)
    assert s2.engines_due(ASIN) == ["exa"]
    before = wl.precheck(ASIN, lambda u, timeout=0: page(GOOD))
    assert before[2] == [K1]
    (_, _, citable, _), _ = run_search(repo, s2, checked=before)
    assert sorted(citable) == sorted([E1, K1])


def test_already_enough_or_searched_or_no_budget_is_untouched(repo):
    post = Post(exa=[E1])
    checked = ({"third": [], "prior": []}, {}, [E1, E2], {"a", "b"})
    assert run_search(repo, searcher(repo, post), checked=checked)[0] is checked
    assert run_search(repo, None, checked=checked)[0] is checked
    short = ({"third": [], "prior": []}, {}, [], set())
    assert run_search(repo, searcher(repo, post, limit=0), checked=short)[0] is short
    assert post.calls == []
    run_search(repo, searcher(repo, post))
    n = len(post.calls)
    run_search(repo, searcher(repo, post))
    assert len(post.calls) == n  # 引いた商品は間が空くまで引き直さない


def test_retry_interval(repo):
    s = searcher(repo, Post())
    s.store[ASIN] = {"engines": {"exa": "2026-12-10", "keenable": "2026-12-20"}, "sources": []}
    assert s.engines_due(ASIN) == []
    assert s.engines_due(ASIN, new_product=True) == ["exa"]


def test_exa_month_cap_and_usage_counted_before_call(repo):
    post = Post(exa=es.SearchError("http_500"), keenable=[K1])
    s = searcher(repo, post, exa_month_max=1)
    run_search(repo, s)
    assert json.loads((repo / "state" / es.USAGE_NAME).read_text()) == {"2026-12": 1}
    assert s.engines() == ["keenable"] and s.off["exa"] == "month_cap"
    (repo / "state" / es.USAGE_NAME).write_text('{"2026-12": "x"}')
    assert searcher(repo, post).engines() == ["keenable"]  # 読めない数字なら使わない
    (repo / "state" / es.USAGE_NAME).write_text('{"2026-1')
    assert searcher(repo, post).engines() == ["keenable"]  # 壊れたファイルでも 0 回に戻さない


@pytest.mark.parametrize("err,calls_exa", [
    (es.SearchError("http_402", fatal=True), 1), (es.SearchError("TimeoutError"), es.FAIL_LIMIT)])
def test_failing_engine_is_turned_off_for_the_run(repo, monkeypatch, err, calls_exa):
    monkeypatch.setattr(es, "query_for", lambda asin: "ブリオ 33506")
    post = Post(exa=err, keenable=[])
    s = searcher(repo, post, limit=9)
    for i in range(6):
        s.search(f"B0TEST000{i}", (), lambda new: (set(), False))
    assert sum(c[0] == "exa" for c in post.calls) == calls_exa
    assert sum(c[0] == "keenable" for c in post.calls) == 6
    assert "exa" in s.off


def test_all_engines_failed_is_not_recorded_as_searched(repo):
    post = Post(exa=es.SearchError("http_500"), keenable=es.SearchError("http_500"))
    s = searcher(repo, post)
    checked = ({"third": [], "prior": []}, {}, [], set())
    # 元の結果をそのまま返す (backfill_sources が見直しの期限を先へ延ばさないための目印)
    got, stats = run_search(repo, s, checked=checked)
    assert got is checked and stats == {} and ASIN not in s.store
    assert s.engines_due(ASIN) == ["exa", "keenable"]


def test_requests_and_key_not_in_errors(repo, monkeypatch, tmp_path):
    post = Post()
    es.exa_search("q", "SECRET", post=post)
    es.keenable_search("q", post=post)
    exa, keen = post.calls
    assert exa[1]["numResults"] <= 10 and exa[2] == {"x-api-key": "SECRET"}
    assert keen[1]["disable_cards"] is True and "SECRET" not in json.dumps(keen)

    def boom(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 402, "SECRET", {}, io.BytesIO(b"SECRET"))
    monkeypatch.setattr(es.urllib.request, "urlopen", boom)
    with pytest.raises(es.SearchError) as e:
        es.exa_search("q", "SECRET")
    assert e.value.fatal and str(e.value) == "http_402"


def test_broken_response_is_a_search_error(monkeypatch):
    def boom(req, timeout):
        raise es.http.client.IncompleteRead(b"")
    monkeypatch.setattr(es.urllib.request, "urlopen", boom)
    with pytest.raises(es.SearchError):
        es.keenable_search("q")


def test_kept_urls_are_one_per_site():
    sns = [{"url": f"https://{h}/p"} for h in ("youtube.com", "x.com", "instagram.com", "tiktok.com",
                                               "www.youtube.com", "m.youtube.com")]
    got = [s["url"] for s in es._one_per_site(sns + [{"url": E1}])]
    assert got == ["https://youtube.com/p", E1]


def test_read_key(tmp_path):
    p = tmp_path / "exa.env"
    p.write_text('\ufeff# memo\nexport OTHER=1\nEXA_API_KEY = "abc"\n', encoding="utf-8")
    assert es.read_key(p) == "abc"
    assert es.read_key(tmp_path / "none") == "" and es.read_key(None) == ""


def test_pick_new_excludes_shops_known_and_same_host():
    rows = [("https://www.amazon.co.jp/dp/B0TEST0001/", ""), (E1, "t"), (E1 + "2", ""), (E2, ""),
            ("https://cards.keenable.ai/x", ""), ("https://achikochi-data.com/r/1", ""), ("http://[bad", ""),
            (K1, "")]
    assert es.pick_new(rows, {E2}) == [(E1, "t"), (K1, "")]


# ---------------------------------------------------------------- 別の商品のページを通さない

@pytest.mark.parametrize("host", ["keenable.ai", "cards.keenable.ai", "hobbyfun.asia", "achikochi-data.com",
                                  "horishoten.co.jp", "hobbyland-pochi.net", "orange-book.com"])
def test_copied_catalogue_hosts_are_not_third_party(host):
    assert sc.host_kind(host, f"https://{host}/a") != "third_party"


def test_same_page_with_or_without_slash_is_not_opened_twice(repo, monkeypatch):
    assert es.pick_new([(E1 + "/", "題")], {E1}) == []
    ex = {E1: ("ok", "Flight 33506 status", ["33506"], 200), E2: ("ok", "ブリオの 33506", ["33506"], 200)}
    cand = {"third": [(E1, ""), (E2, "")], "prior": [], "asin": ASIN}
    monkeypatch.setattr(bjp, "source_candidates", lambda *a, **k: dict(cand, mall=[], dead=set()))
    assert bjp.citable_urls(cand, ex) == [E2]
    note = bjp._sources_note(ASIN, no_web=True, excerpts=ex)
    assert note.count("参考 (本文に") == 1  # 書き手への注記も同じ判定


def test_prior_source_is_kept_as_prior(repo, monkeypatch):
    monkeypatch.setattr(sc, "prior_article_urls", lambda asin, *a, **k: (E1 + "/",))
    monkeypatch.setattr(es, "saved_sources", lambda asin, path=None: [(E1, "題")])
    cand = bjp.source_candidates(ASIN, no_web=True)
    assert bjp.excerpt_targets(cand) == [E1 + "/"] and not cand["extra"]
    assert wl.known_targets(cand) == [E1 + "/"]


def test_model_number_required_only_for_extra(repo):
    other = page("ブリオ レールウェイ トンネル 33999 の紹介です。別の商品")
    ex = bjp._fetch_excerpts(ASIN, [E1], fetch=lambda u, timeout=0: other)
    cand = {"third": [(E1, "")], "prior": [], "asin": ASIN}
    assert bjp.citable_urls(dict(cand, extra=set()), ex) == [E1]
    assert bjp.citable_urls(dict(cand, extra={E1}), ex) == []


def test_product_without_model_number_is_not_required(repo, monkeypatch):
    monkeypatch.setattr(bjp, "_amazon_item", lambda a: {"title": "ブリオ レールウェイ トンネル"})
    ex = bjp._fetch_excerpts(ASIN, [E1], fetch=lambda u, timeout=0: page("ブリオ レールウェイ トンネル の紹介"))
    assert bjp.citable_urls({"third": [(E1, "")], "prior": [], "asin": ASIN, "extra": {E1}}, ex) == [E1]


def test_sources_note_marks_mismatch_as_reference(repo):
    es._save(repo / "state" / es.SOURCES_NAME, {ASIN: {"sources": [{"url": E1, "title": "x"}]}})
    bad = {E1: ("ok", "ブリオ レールウェイ トンネル", ["レールウェイ", "ブリオ", "トンネル"], 200)}
    note = bjp._sources_note(ASIN, no_web=True, excerpts=bad)
    assert E1 in note and "出典にしない" in note


# ---------------------------------------------------------------- public に出る出典の状態

def test_extra_urls_are_not_recorded_nor_seen_as_new(repo):
    es._save(repo / "state" / es.SOURCES_NAME, {ASIN: {"sources": [{"url": E1, "title": "x"}]}})
    cand = bjp.source_candidates(ASIN, no_web=True)
    assert E1 in bjp.excerpt_targets(cand)
    assert wl.known_targets(cand) == [] and wl.checked_urls(cand) == []
    status = {}
    today = JST_NOW.date()
    source_status.record(status, ASIN, sites=1, need=2, checked_urls=wl.checked_urls(cand), today=today,
                         new_product=False)
    assert E1 not in json.dumps(status)
    assert wl.not_due_asins(status, today) == {ASIN}


# ---------------------------------------------------------------- 記事レーンへの接続

@pytest.fixture()
def slane(lane, monkeypatch):  # noqa: F811
    monkeypatch.setenv(es.SOURCES_ENV, "")  # cmd_run が書き換える。終わったら戻す
    monkeypatch.setattr(wl, "backlog_origins", lambda *a, **k: [])
    seen = []

    def fake(env, ledger, s, asin, checked, need, stats, new_product=False, page_blocks=None):
        if s is None or len(checked[3]) >= need or not s.engines_due(asin):
            return checked
        s.left -= 1
        s.store[asin] = {"engines": {e: s.today.isoformat() for e in s.engines()}, "sources": []}
        seen.append(asin)
        ledger.add("extra_search", asin=asin, ok=True, sites=2, need=need)
        stats["extra_searched"] = stats.get("extra_searched", 0) + 1
        return checked[0], checked[1], ["https://review.example.jp/a", "https://blog.example.com/b"], {"a", "b"}

    monkeypatch.setattr(wl, "extra_search", fake)
    lane.searched = seen
    return lane


def test_process_writes_after_extra_search(slane):
    slane.sites[A1] = 0
    slane.picked["origins"] = slane.picked["origins"][:1]
    slane.run(Writer([wresult(article(A1))]), "--max-extra-searches", "3")
    assert slane.searched == [A1]
    assert len(events(slane, "pr")) == 1 and not events(slane, "skip_sources")


def test_default_off_and_dry_run_do_not_search(slane):
    slane.sites[A1] = 0
    slane.picked["origins"] = slane.picked["origins"][:1]
    slane.run(Writer([]))
    slane.run(Writer([]), "--dry-run", "--max-extra-searches", "3")
    assert slane.searched == []


def test_backfill_turns_waiting_product_into_writable(slane, monkeypatch):
    slane.picked["origins"] = []
    slane.sites[A1] = slane.sites[A2] = 0
    monkeypatch.setattr(sb, "_fetched_at", lambda per, a: None if a == A2 else "2026-11-01")
    row = {"state": "insufficient", "sites": 0, "need": 2, "checked_at": "2026-11-10",
           "recheck_after": "2027-02-08", "checked_urls": []}
    slane.state.mkdir(exist_ok=True)
    source_status.save(slane.state / source_status.FILE_NAME, {A1: dict(row), A2: dict(row)})
    slane.run(Writer([]), "--max-extra-searches", "3")
    assert slane.searched == [A1]  # A2 は商品データが無く、届いても書けない
    st = source_status.load(slane.state / source_status.FILE_NAME)
    assert st[A1]["state"] == "writable" and st[A2] == row


def test_backfill_leaves_status_when_search_unavailable(slane, monkeypatch):
    slane.picked["origins"] = []
    slane.sites[A1] = 0
    monkeypatch.setattr(sb, "_fetched_at", lambda per, a: "2026-11-01")
    monkeypatch.setattr(wl, "extra_search", lambda env, l, s, asin, checked, *a, **k: checked)
    row = {"state": "insufficient", "sites": 0, "need": 2, "checked_at": "2026-11-10",
           "recheck_after": "2027-02-08", "checked_urls": []}
    slane.state.mkdir(exist_ok=True)
    source_status.save(slane.state / source_status.FILE_NAME, {A1: dict(row)})
    slane.run(Writer([]), "--max-extra-searches", "3")
    assert source_status.load(slane.state / source_status.FILE_NAME)[A1] == row


def test_recent_skip_is_lifted_after_extra_search():
    ts = wl.iso(NOW)
    rows = [{"event": "skip_sources", "asin": A1, "ts": ts}, {"event": "skip_sources", "asin": A2, "ts": ts},
            {"event": "extra_search", "asin": A1, "ok": True, "ts": ts},
            {"event": "extra_search", "asin": A2, "ok": False, "ts": ts}]
    assert wl.recent_skips(rows, NOW) == {A2}


def test_ready_products_come_first_without_prefetched_sites(repo):
    per = repo / "data" / "raw" / "per_asin"
    scorer = SimpleNamespace(score_asin=lambda a: {}, should_defer=lambda r: True)
    assert sb.candidates((), 5, per_dir=str(per), scorer=scorer) == []
    assert sb.candidates((), 5, per_dir=str(per), scorer=scorer, ready={ASIN}) == [ASIN]
    es._save(repo / "state" / es.SOURCES_NAME, {ASIN: {"sources": [{"url": E1}]}, A1: {"sources": []}})
    assert wl.extra_ready({ASIN: {"state": "writable"}, A1: {"state": "writable"}}) == {ASIN}
    assert wl.extra_ready({ASIN: {"state": "written"}}) == set()


def test_report_line():
    rows = [{"event": "run_start", "run_id": "r", "jst_date": TODAY, "ts": wl.iso(NOW)},
            {"event": "extra_search_off", "run_id": "r", "engines": {"exa": "no_key"}, "ts": wl.iso(NOW)},
            {"event": "run_end", "run_id": "r", "extra_searched": 4, "extra_ok": 1, "ts": wl.iso(NOW)}]
    assert "4 商品・届いた 1・使えなかった検索: exa (no_key)" in wl.build_report(rows, None, NOW)


def test_spent_sources_do_not_count_in_the_search(repo):
    """繰り返し落ちた商品は、渡し済みの出典を除いた数で足りるかを見て、別の検索に回る。"""
    post = Post(exa=[E1], keenable=[K1])
    env = SimpleNamespace(fetch=lambda u, timeout=0: page(GOOD), now=lambda: JST_NOW,
                          spent={ASIN: {"offered": {wl.normalize_url(E1)}, "cited": set()}})
    checked = (bjp.source_candidates(ASIN, no_web=True), {}, [], [])
    out = wl.extra_search(env, wl.Ledger(repo / "state", "r", env), searcher(repo, post), ASIN, checked, 1, {})
    assert [c[0] for c in post.calls] == ["exa", "keenable"]  # E1 だけでは足りない
    assert out[2] == [K1] and len(out[3]) == 1


def test_new_page_is_kept_when_saved_sources_are_full(repo):
    """前からある出典で枠 (KEEP_MAX) が埋まっていても、同じサイトでも、今回見つけたページを残す。"""
    old = [{"url": f"https://old{i}.example{i}.com/x", "title": "t", "engine": "exa"} for i in range(es.KEEP_MAX)]
    old[0]["url"] = E1.rsplit("/", 1)[0] + "/old"
    (repo / "state" / es.SOURCES_NAME).write_text(json.dumps({ASIN: {"engines": {}, "sources": old}}), encoding="utf-8")
    env = SimpleNamespace(fetch=lambda u, timeout=0: page(GOOD), now=lambda: JST_NOW,
                          spent={ASIN: {"offered": {wl.normalize_url(s["url"]) for s in old}, "cited": set()}})
    out = wl.extra_search(env, wl.Ledger(repo / "state", "r", env), searcher(repo, Post(exa=[E1, E2])), ASIN,
                          (bjp.source_candidates(ASIN, no_web=True), {}, [], []), 2, {})
    assert sorted(out[2]) == sorted([E1, E2]) and len(out[3]) == 2


def test_backfill_brings_back_a_spent_product_only_with_a_new_page(repo, monkeypatch):
    monkeypatch.setattr(wl, "required_non_sales_sites", lambda asin: 1)
    env = SimpleNamespace(fetch=lambda u, timeout=0: page(GOOD), now=lambda: JST_NOW,
                          spent={ASIN: {"offered": {wl.normalize_url(E1)}, "cited": set()}})
    for found, state in ((E1, "insufficient"), (E2, "writable")):
        (repo / "state" / es.SOURCES_NAME).unlink(missing_ok=True)
        status = {ASIN: {"state": "insufficient", "checked_urls": []}}
        wl.backfill_sources(env, wl.Ledger(repo / "state", "r", env), searcher(repo, Post(exa=[found])), status,
                            "2026-12-27", {})
        assert (status[ASIN]["state"] == "writable") == (state == "writable"), found
