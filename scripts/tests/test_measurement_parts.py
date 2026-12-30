"""測定・設計・監視の部品の総点検 (2026-12-30) で直した所と、テストが薄かった入口のテスト。"""
from __future__ import annotations

import datetime as dt
import json
import pathlib
import re
import subprocess
import sys
import types

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import age_semantics  # noqa: E402
import build_demand_keywords as bdk  # noqa: E402
import build_discounts  # noqa: E402
import build_feature_lists as bfl  # noqa: E402
import build_post  # noqa: E402
import build_price_dashboard as dash  # noqa: E402
import decide_panel as dp  # noqa: E402
import format_affiliate_click_report as clicks  # noqa: E402
import kw_score  # noqa: E402
import play_facts  # noqa: E402
import price_overlay  # noqa: E402
import score_calculator as sc  # noqa: E402

from scripts import aggregate_link_reports as links  # noqa: E402
from scripts import append_analytics_history as hist  # noqa: E402
from scripts import append_census_history as census  # noqa: E402
from scripts import check_article_source_hijack as hijack  # noqa: E402
from scripts import check_pages_size as pages  # noqa: E402
from scripts import close_expired_analytics_issues as expire  # noqa: E402
from scripts import detect_query_intent as intent  # noqa: E402
from scripts import fetch_ga4  # noqa: E402
from scripts import gitlab_api  # noqa: E402
from scripts import inspect_gsc_index as inspect_index  # noqa: E402
from scripts import open_catalog_brand_issue as catalog  # noqa: E402
from scripts import prune_stale_branches as prune  # noqa: E402
from scripts import record_asin_origin as origin  # noqa: E402

UTC = dt.timezone.utc
NOW = dt.datetime.now(UTC)


def _done(out="", code=0, err=""):
    return types.SimpleNamespace(returncode=code, stdout=out, stderr=err)


# ---------------------------------------------------------------- 日次の GA4 / GSC

def _daily_steps():
    wf = yaml.safe_load((ROOT / ".github/workflows/18-analytics-daily.yml").read_text(encoding="utf-8"))
    return {s.get("id"): s for s in wf["jobs"]["accumulate"]["steps"] if s.get("id")}


def test_daily_ga4_fetches_exactly_one_finished_day():
    run = _daily_steps()["ga4"]["run"]
    assert "--inclusive-days" in run
    assert re.search(r'--end-date "\$\(TZ=Asia/Tokyo date -d yesterday \+%F\)"', run)
    day = dt.date(2026, 1, 5)
    assert fetch_ga4.compute_range(1, day.isoformat(), 0, True) == (day, day)


@pytest.mark.parametrize("ga4_ok,gsc_ok", [(True, False), (False, True)])
def test_daily_append_survives_one_failed_source(tmp_path, monkeypatch, ga4_ok, gsc_ok):
    """片方の取得が失敗した日も、取れた側は履歴に入る (前は argparse が落ちて両方失われた)。"""
    run = _daily_steps()["append"]["run"]
    assert '--ga4 "$GA4_IN" --gsc "$GSC_IN"' in run
    rng = {"start": "2026-01-05", "end": "2026-01-05"}
    files = {}
    for name in ("ga4", "gsc"):
        files[name] = tmp_path / f"{name}.json"
        files[name].write_text(json.dumps({"range": rng, "totals": {}}), encoding="utf-8")
    out = tmp_path / "history"
    monkeypatch.setattr(sys, "argv", ["x", "--ga4", str(files["ga4"]) if ga4_ok else "",
                                      "--gsc", str(files["gsc"]) if gsc_ok else "", "--history-dir", str(out)])
    assert hist.main() == 0
    assert (out / hist.GA4_TOTALS_FILE).exists() is ga4_ok
    assert (out / hist.GSC_TOTALS_FILE).exists() is gsc_ok


def test_replace_ga4_swaps_only_the_given_days(tmp_path, monkeypatch):
    import argparse

    import scripts.backfill_analytics_history as backfill

    def day(prop, sa, days, top_n, end_date=None, inclusive_days=False):
        assert (days, inclusive_days) == (1, True)
        return {"range": {"end": end_date}, "totals": {"screenPageViews_sum": 1},
                "by_page": [{"pagePath": "/x/", "screenPageViews": 1}]}

    monkeypatch.setattr(backfill, "fetch_ga4", day)
    for name in (hist.GA4_PAGES_FILE, hist.GA4_TOTALS_FILE):
        (tmp_path / name).write_text("".join(
            json.dumps({"date": d, "screenPageViews": 9, "screenPageViews_sum": 9}) + "\n"
            for d in ("2026-01-01", "2026-01-02", "2026-01-04")), encoding="utf-8")
    args = argparse.Namespace(property_id="p", sa_json="{}", top_n=5, sleep_seconds=0)
    backfill.replace_ga4(dt.date(2026, 1, 2), dt.date(2026, 1, 3), tmp_path, args)
    rows = [json.loads(x) for x in (tmp_path / hist.GA4_TOTALS_FILE).read_text(encoding="utf-8").splitlines()]
    assert [(r["date"], r["screenPageViews_sum"]) for r in rows] == [
        ("2026-01-01", 9), ("2026-01-02", 1), ("2026-01-03", 1), ("2026-01-04", 9)]


# ---------------------------------------------------------------- インデックスの調査

def test_urls_that_failed_inspection_are_not_counted_as_indexed(tmp_path):
    urls = {a: f"https://navi.omcha.jp/products/{a.lower()}/" for a in ("B000000001", "B000000002", "B000000003")}
    articles = tmp_path / "articles"
    articles.mkdir()
    for a in urls:
        (articles / f"2026-01-01-{a}.json").write_text("{}", encoding="utf-8")
    h = tmp_path / "history"
    raw = "検出 - インデックス未登録"

    def census_of(day, not_indexed, errors):
        return {"fetched_at": f"{day}T00:00:00+00:00", "totals": {},
                "not_indexed_urls": [{"url": urls[a], "coverage_state": raw} for a in not_indexed],
                "errors": [{"url": urls[a], "error": "quota"} for a in errors]}

    census.run(census_of("2026-01-05", ["B000000001", "B000000002"], []), h, articles, tmp_path / "none")
    # 1 は検査に失敗、2 は本当に登録された、3 は初めて見た失敗 (状態は分からないので載せない)
    census.run(census_of("2026-01-12", [], ["B000000001", "B000000003"]), h, articles, tmp_path / "none")
    last = json.loads((h / census.CENSUS_HISTORY_FILE).read_text(encoding="utf-8").splitlines()[-1])
    assert last["cohort"]["exited_indexed"] == 1
    states = json.loads((h / census.CENSUS_URL_STATES_FILE).read_text(encoding="utf-8"))["states"]
    assert states == {urls["B000000001"]: "discovered_not_indexed"}
    log = [json.loads(x) for x in
           (h / census.CENSUS_URL_STATES_HISTORY_FILE).read_text(encoding="utf-8").splitlines()]
    assert [(r["url"], r["state"]) for r in log if r["date"] == "2026-01-12"] == [(urls["B000000002"], "indexed")]


def _fake_google(monkeypatch, replies):
    """URL ごとの返事 (dict か例外) を返す Search Console の代わり。"""
    class HttpError(Exception):
        def __init__(self, status, content=b""):
            super().__init__(f"http {status}")
            self.resp, self.content = types.SimpleNamespace(status=status), content

    errors = types.ModuleType("googleapiclient.errors")
    errors.HttpError = HttpError
    monkeypatch.setitem(sys.modules, "googleapiclient", types.ModuleType("googleapiclient"))
    monkeypatch.setitem(sys.modules, "googleapiclient.errors", errors)
    calls = []

    class Service:
        def urlInspection(self): return self
        def index(self): return self

        def inspect(self, body):
            self.url = body["inspectionUrl"]
            return self

        def execute(self):
            calls.append(self.url)
            r = replies(self.url, HttpError)
            if isinstance(r, Exception):
                raise r
            return r

    monkeypatch.setattr(inspect_index, "_build_service", lambda *a: Service())
    monkeypatch.setattr(inspect_index.time, "sleep", lambda s: None)
    return calls


def test_inspection_separates_results_and_errors(monkeypatch):
    def reply(url, err):
        if url.endswith("b"):
            return err(404)
        return {"inspectionResult": {"indexStatusResult": {"verdict": "PASS", "coverageState": "ok"}}}

    _fake_google(monkeypatch, reply)
    ok, errors, info = inspect_index.inspect_urls(("a", "b", "c"), "s", ["u/b", "u/c", "u/a"], 1000, 1)
    assert [r["url"] for r in ok] == ["u/a", "u/c"] and ok[0]["verdict"] == "PASS"
    assert [e["url"] for e in errors] == ["u/b"] and not info["tripped"]


def test_inspection_stops_calling_after_the_quota_is_gone(monkeypatch):
    calls = _fake_google(monkeypatch, lambda url, err: err(403, b"quotaExceeded"))
    ok, errors, info = inspect_index.inspect_urls(("a", "b", "c"), "s", [f"u/{i}" for i in range(20)], 1000, 1,
                                                  circuit_breaker_threshold=3)
    assert ok == [] and len(errors) == 20 and info["tripped"]
    assert len(calls) == 3


# ---------------------------------------------------------------- 点・年齢・大きさ

@pytest.mark.parametrize("name,want", [
    ("ナーフ コマンダー RD-6 ダーツ20本セット", "本体"),
    ("エックスショット ダーツ12本付属", "本体"),
    ("ナーフ エリート2.0 ダーツ12本付き", "本体"),
    ("つみき 50ピース 専用ケース付き", "本体"),
    ("顕微鏡 スマホアダプター付き", "本体"),
    ("ロボット 拡張機能つき", "本体"),
    ("ナーフ エリート2.0 ダーツ 20本入り", "消耗品"),
    ("ミニカー 収納ケース", "付属品"),
    ("ミニカー 収納ケース ラベル付き", "付属品"),
    ("GraviTrax 拡張セット", "部品"),
    ("ミニカー用 専用シール貼付", "消耗品"),
    ("プラレール 専用スタンド取付用", "付属品"),
])
def test_attached_extras_do_not_change_what_the_item_is(name, want):
    assert play_facts.unit_of(name, []) == want


@pytest.mark.parametrize("text,want", [
    ("130cm目安（シリーズ全体は90〜140cm）", None),
    ("子ども〜大人（体重100kg以下）", None),
    ("3+", 36), ("3以上", 36), ("20代〜", 240), ("4", 48),
    ("小学1〜4年生レベル", 72), ("小学3年生から", 96),
    ("6ヶ月〜", 6), ("3歳以上", 36), ("対象年齢の記載なし", None),
    ("対象年齢（目安）: 3+", 36), ("3 (目安)", 36), ("身長80〜100cm", None), ("約10-15分", None),
    ("小学3年生未満", None),
])
def test_age_reads_only_ages(text, want):
    assert build_post._parse_age_min_months_or_none(text) == want


def test_grades_are_read_in_one_place():
    assert age_semantics.min_months_from_words("小学２年生") == 84
    assert bfl.parse_min_months("小学3〜4年生") == 96


def test_size_uses_the_unit_of_each_side():
    assert dp.size_tile(["本体サイズ：22.5cm x 22.5cm 厚さ33mm"], {})["value"] == "約 22×22×3.3 cm"
    assert dp.size_tile(["本体サイズ：200×100×50mm"], {})["value"] == "約 20×10×5 cm"


def test_battery_count_can_have_two_digits():
    assert dp.battery_tile(["単４電池11個使用"])["value"].endswith("× 11")
    assert dp.battery_tile(["単3電池×12"])["value"].endswith("× 12")


def _bd(**kw):
    return {"maker_level": 3, "edu": 2, **{k: 0 for k in ("proven", "split", "vary", "step", "end", "part")}, **kw}


def _sr(bd):
    t = sc.total(bd)
    return sc.ScoreResult(total_100=t, ivs_score=t / 20, breakdown=bd,
                          labels={"edu": ["ことば", "想像"], "unit": "本体", "kind": "toy"})


def test_words_match_the_single_use_score():
    bd = _bd(end=1, step=1)
    assert dp._axis_note("longevity", bd, {}) == "飾る・使い切りが中心"
    told = sc.explain(_sr(bd))
    more = told["more"]
    assert "難しさ・年齢の段階がある" in [w for _, w, _ in told["plus"]]
    assert "くり返し遊べる" not in [w for _, w, _ in told["plus"]]      # 加点と不足に同じ言葉を出さない
    assert "難しさの段階" not in more      # 記載はあるので「書かれていない」と言わない
    assert sc.low_reason(_sr(_bd(end=1, split=1, vary=1, edu=3)), 100) == "飾る・使い切りが中心のため"


# ---------------------------------------------------------------- 値段・割引

def test_usual_price_counts_the_price_held_before_the_window():
    w = dash._WINDOW_DAYS
    hist_points = [(NOW - dt.timedelta(days=w + 3), 3000), (NOW - dt.timedelta(days=w - 11), 2000)]
    window = dash.carried_window(hist_points, NOW - dt.timedelta(days=w), NOW)
    assert [p for _, p in window] == [3000, 2000]
    held = dash.usual_price(window, NOW - dt.timedelta(days=w), NOW)[1]
    assert held[3000] == pytest.approx(11)      # 窓の中の 11 日だけを数える
    old = [(NOW - dt.timedelta(days=200), 9000), (NOW - dt.timedelta(days=10), 2200)]
    assert [p for _, p in dash.carried_window(old, NOW - dt.timedelta(days=w), NOW)] == [2200]


def test_no_discount_for_unavailable_or_used_only(tmp_path):
    ts = NOW.isoformat()
    path = tmp_path / "latest.json"
    out_of_stock = "現在在庫切れです。"
    assert price_overlay.is_explicitly_unavailable(out_of_stock)
    path.write_text(json.dumps({"items": {
        "B000000001": {"off": 30, "p": 1000, "ts": ts},
        "B000000002": {"off": 30, "p": 1000, "ts": ts, "avail": out_of_stock},
        "B000000003": {"off": 30, "used_p": 500, "ts": ts},
    }}), encoding="utf-8")
    got = build_discounts._load_price_watch_items(path, min_pct=10, watch_stale_days=3, now=NOW)
    assert set(got) == {"B000000001"}


# ---------------------------------------------------------------- 検索の需要

def test_one_broken_line_does_not_drop_the_whole_history(tmp_path):
    p = tmp_path / "h.jsonl"
    row = {"date": "2026-01-05", "query": "積み木", "impressions": 10, "clicks": 1, "position": 4}
    p.write_text(json.dumps(row) + "\n{broken\n[]\n" + json.dumps({**row, "date": "2026-01-06"}) + "\n",
                 encoding="utf-8")
    assert bdk.load_wp_rank_stats(p)["積み木"]["imp"] == 20
    assert bdk.wp_history_last_date(p) == "2026-01-06"


def test_failed_supply_search_is_unknown_not_zero(tmp_path):
    p = tmp_path / "s.json"
    p.write_text(json.dumps({"results": [{"keyword": "a", "hits": 0, "error": "429"},
                                         {"keyword": "b", "hits": 0, "error": None}]}), encoding="utf-8")
    assert kw_score.load_supply(p) == {"b": 0}


def test_page_over_the_limit_does_not_age_out():
    def gsc(end, first):
        rows = [("https://x/a/", 100 if first else 200), ("https://x/b/", 200 if first else 100)]
        return {"range": {"end": end}, "by_combo": [
            {"page": u, "query": "使い方", "impressions": n, "clicks": 0, "position": 5} for u, n in rows]}

    prev = intent.detect(gsc("2026-01-05", True), max_results=1)
    for week in range(12):      # b は毎週条件を満たすが、上位 1 件には入らない
        prev = intent.detect(gsc(f"2026-02-{week + 1:02d}", False), max_results=1, previous=prev)
    got = {r["page"]: r["weeks_since_confirmed"] for r in prev["detected"]}
    assert got == {"https://x/a/": 0, "https://x/b/": 0}


# ---------------------------------------------------------------- クリックの表

@pytest.mark.parametrize("path,want", [("/birthday-age-3/", "誕生日"), ("/dreamswitch-hikaku/", "シリーズ比較"),
                                       ("/english-toys/", "テーマ別"), ("/about/", "その他")])
def test_page_types(path, want):
    assert clicks.page_type(path) == want
    assert want in clicks.PAGE_TYPES      # 並び順の一覧に無い種類が 1 件でも来ると、表を作れずに落ちる


def test_every_xmas_nav_slot_in_the_template_is_in_the_table():
    html = "".join(p.read_text(encoding="utf-8") for p in (ROOT / "hugo/layouts/partials").glob("xmas_*.html"))
    used = set(re.findall(r'data-nav-slot="(xmas-[a-z-]+)"', html))
    known = {s for s, _ in clicks.XMAS_NAV_SLOTS + clicks.XMAS_OMCHA_SLOTS}
    # ハブと、下のページどうしのリンクは「そのほか」に入れる
    assert {s for s in used if not s.startswith(("xmas-hub-", "xmas-links-"))} <= known
    assert clicks.slot_group("cmp-final") == "特集・一覧"


# ---------------------------------------------------------------- 監視

def test_pages_size_looks_past_the_first_page():
    calls = []

    def fetch(path, raw=False):
        calls.append(path)
        if raw:
            return "PAGES_ARTIFACT_BYTES=5"
        if "&page=1" in path:
            return [{"id": 1, "name": "other"}] * 2
        return [{"id": 2, "name": "pages"}]

    assert pages.latest_measurement("p", "t", scan=2, fetch=fetch)["bytes"] == 5
    assert len(calls) == 3


def test_pages_size_that_cannot_be_measured_is_not_green(monkeypatch):
    monkeypatch.setenv("GITLAB_TOKEN", "t")
    monkeypatch.setattr(pages, "latest_measurement", lambda *a, **k: None)
    assert pages.main(["--dry-run"]) == 3


@pytest.mark.parametrize("statuses,code", [(["unknown"] * 20, 1), (["ok"] + ["unknown"] * 19, 0),
                                           (["unknown"] * 3, 0)])
def test_source_check_that_read_nothing_is_red(monkeypatch, statuses, code):
    hosts = {f"h{i}.jp": {"articles": {"a"}, "urls": {f"https://h{i}.jp/"}} for i in range(len(statuses))}
    monkeypatch.setattr(hijack, "collect", lambda p: hosts)
    monkeypatch.setattr(hijack, "collect_placeholders", lambda p: [])
    monkeypatch.setattr(hijack.source_sites, "is_hijacked", lambda h: False)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    left = iter(statuses)
    monkeypatch.setattr(hijack, "check_host", lambda h, e, t: {"host": h, "kind": None, "status": next(left),
                                                               "articles": ["a"]})
    assert hijack.main(["--workers", "1"]) == code


# ---------------------------------------------------------------- 期限切れの Issue

def _issue(n, day, key="k"):
    return {"number": n, "title": "t", "body": f"<!-- analytics-expires:{day} -->\n<!-- a-1:{key}{n} -->"}


def _run_expire(monkeypatch, issues, *argv, fail_on=None):
    closed, saved = [], []

    def close(repo, number, expiry):
        if number == fail_on:
            raise subprocess.CalledProcessError(1, "gh")
        closed.append(number)

    monkeypatch.setattr(expire, "search_marked_issues", lambda repo: issues)
    monkeypatch.setattr(expire, "close_issue", close)
    monkeypatch.setattr(expire, "extract_dedup_keys", lambda body: {"a-1": re.findall(r"a-1:(\S+)", body)})
    monkeypatch.setattr(expire, "write_closed_keys", saved.append)
    monkeypatch.setattr(sys, "argv", ["x", "--repo", "o/r", "--today", "2026-01-10", *argv])
    return closed, saved


def test_expired_issues_are_closed_oldest_first_up_to_the_limit(monkeypatch):
    issues = [_issue(1, "2026-01-09"), _issue(2, "2026-01-01"), _issue(3, "2026-01-10"),
              {"number": 4, "body": "期限なし"}]
    closed, saved = _run_expire(monkeypatch, issues, "--max-close", "1")
    assert expire.main() == 0
    assert closed == [2] and saved == [{"a-1": ["k2"]}]


def test_expired_issues_dry_run_and_partial_failure(monkeypatch):
    issues = [_issue(1, "2026-01-01"), _issue(2, "2026-01-02")]
    closed, saved = _run_expire(monkeypatch, issues, "--dry-run")
    assert expire.main() == 0 and closed == [] and saved == []
    closed, saved = _run_expire(monkeypatch, issues, fail_on=2)
    with pytest.raises(subprocess.CalledProcessError):
        expire.main()
    assert closed == [1] and saved == [{"a-1": ["k1"]}]      # 閉じた分のキーは残す


def test_nothing_expired_clears_the_old_keys(monkeypatch):
    closed, saved = _run_expire(monkeypatch, [_issue(1, "2026-02-01")])
    assert expire.main() == 0 and closed == [] and saved == [{}]


# ---------------------------------------------------------------- ブランチの掃除

def _branches(monkeypatch, delete_code=0):
    old, new = (NOW - dt.timedelta(days=30)).isoformat(), NOW.isoformat()
    refs = "\n".join(f"origin/{n}\t{t}" for n, t in (
        ("main", old), ("jules-lock/B0", old), ("add-article-1", old), ("still-open", old),
        ("no-pr", old), ("add-article-2", new))) + "\n壊れた行\n"
    prs = json.dumps([{"headRefName": n, "state": s} for n, s in (
        ("add-article-1", "MERGED"), ("add-article-2", "MERGED"), ("still-open", "CLOSED"),
        ("still-open", "OPEN"), ("jules-lock/B0", "CLOSED"))])
    deleted = []

    def run(args, **kw):
        if args[:2] == ["git", "for-each-ref"]:
            return _done(refs)
        if args[:3] == ["gh", "pr", "list"]:
            return _done(prs)
        if args[:4] == ["gh", "api", "-X", "DELETE"]:
            deleted.append(args[4].rsplit("heads/", 1)[1])
            return _done(code=delete_code, err="403")
        return _done()

    monkeypatch.setattr(prune.subprocess, "run", run)
    return deleted


def test_prune_deletes_only_old_finished_branches(monkeypatch):
    deleted = _branches(monkeypatch)
    assert prune.main(["--dry-run"]) == 0 and deleted == []
    assert prune.main(["--sleep", "0"]) == 0 and deleted == ["add-article-1"]
    assert prune.main(["--min-age-days", "90"]) == 0 and len(deleted) == 1


def test_prune_is_red_when_every_delete_fails(monkeypatch):
    _branches(monkeypatch, delete_code=1)
    assert prune.main(["--sleep", "0"]) == 1


# ---------------------------------------------------------------- 出どころの台帳

def test_origin_cli_appends_once_and_hides_demand_words(tmp_path, monkeypatch):
    out, batch = tmp_path / "o" / "origin.jsonl", tmp_path / "in.jsonl"
    batch.write_text(json.dumps({"asin": "B000000001", "pool": "demand", "source_keyword": "検索語"}) + "\n\n"
                     + json.dumps({"asin": "B000000002", "pool": "supply-random", "source_keyword": "積み木",
                                   "voices_in_prompt": 1}) + "\n", encoding="utf-8")
    base = ["x", "--out", str(out), "--run-id", "1", "--workflow", "w"]
    for _ in range(2):      # 同じ run をやり直しても増えない
        monkeypatch.setattr(sys, "argv", base + ["--input", str(batch)])
        assert origin.main() == 0
    monkeypatch.setattr(sys, "argv", base + ["--asin", "B000000003", "--pool", "cluster"])
    assert origin.main() == 0
    rows = [json.loads(x) for x in out.read_text(encoding="utf-8").splitlines()]
    assert [r["asin"] for r in rows] == ["B000000001", "B000000002", "B000000003"]
    assert rows[0]["source_keyword"] is None and rows[1]["source_keyword"] == "積み木"      # public の台帳
    assert rows[1]["voices_in_prompt"] is True


@pytest.mark.parametrize("extra", [[], ["--asin", "B000000003"]])
def test_origin_cli_rejects_missing_arguments(monkeypatch, extra):
    monkeypatch.setattr(sys, "argv", ["x", "--workflow", "w", *extra])
    with pytest.raises(SystemExit):
        origin.main()


# ---------------------------------------------------------------- 未登録ブランドの Issue

def _catalog(monkeypatch, tmp_path, candidates, *argv, open_items=()):
    p = tmp_path / "c.json"
    p.write_text(json.dumps({"candidates": candidates, "params": {}}), encoding="utf-8")
    created = []

    def run(args, **kw):
        if args[:2] == ["gh", "api"]:
            return _done(json.dumps({"items": list(open_items)}))
        created.append(args)
        return _done("https://example.invalid/1\n")

    monkeypatch.setattr(catalog.subprocess, "run", run)
    monkeypatch.setattr(sys, "argv", ["x", "--repo", "o/r", "--input", str(p), *argv])
    monkeypatch.chdir(tmp_path)
    return created


CANDIDATE = {"display": "Tegu", "product_count": 4, "raw_variants": ["Tegu", "テグ"],
             "examples": [{"asin": "B000000001"}]}


def test_catalog_issue_is_created_once(monkeypatch, tmp_path):
    created = _catalog(monkeypatch, tmp_path, [CANDIDATE])
    assert catalog.main() == 0
    body = created[0][created[0].index("--body") + 1]
    assert f"<!-- {catalog.MARKER} -->" in body and "| `Tegu` | 4 | `Tegu`, `テグ` |" in body
    created = _catalog(monkeypatch, tmp_path, [CANDIDATE], open_items=[{"number": 1, "body": body}])
    assert catalog.main() == 0 and created == []
    # マーカーの名前に触れただけの Issue は「起票済み」に数えない (#6622)
    created = _catalog(monkeypatch, tmp_path, [CANDIDATE], open_items=[{"number": 1, "body": catalog.MARKER}])
    assert catalog.main() == 0 and len(created) == 1


def test_catalog_issue_dry_run_empty_and_missing(monkeypatch, tmp_path):
    created = _catalog(monkeypatch, tmp_path, [CANDIDATE], "--dry-run")
    assert catalog.main() == 0 and created == [] and (tmp_path / "_catalog_brand_issue_preview.md").exists()
    created = _catalog(monkeypatch, tmp_path, [])
    assert catalog.main() == 0 and created == []
    monkeypatch.setattr(sys, "argv", ["x", "--repo", "o/r", "--input", str(tmp_path / "none.json")])
    assert catalog.main() == 2


# ---------------------------------------------------------------- リンクの通報の集計

def _report(n, asin="B000000001", site="楽天市場", **kw):
    return {"number": n, "body": f"### 商品 ASIN\n\n{asin}\n\n### 対象 EC サイト\n\n{site}", **kw}


def test_link_reports_over_the_threshold_are_queued(tmp_path, monkeypatch):
    pages_out = json.dumps([_report(1), _report(2, asin="b000000001")]) + json.dumps([
        _report(3, asin="B000000002"), _report(4, site="Amazon"), _report(5, site="Amazon"),
        _report(6, pull_request={}), _report(7, labels=[{"name": "link-report-processed"}]),
        {"number": 8, "body": "読めない"}])
    monkeypatch.setattr(links.subprocess, "run", lambda *a, **k: _done(pages_out))
    low, counts, gh_out = tmp_path / "low.txt", tmp_path / "counts.json", tmp_path / "out"
    low.write_text("B000000009\n", encoding="utf-8")
    monkeypatch.setenv("GITHUB_OUTPUT", str(gh_out))
    monkeypatch.setattr(sys, "argv", ["x", "--counts-out", str(counts), "--low-confidence-out", str(low)])
    assert links.main() == 0
    assert low.read_text(encoding="utf-8").split() == ["B000000001", "B000000009"]
    data = json.loads(counts.read_text(encoding="utf-8"))
    assert data["total_issues_scanned"] == 6 and data["skipped_unparseable_issue_numbers"] == [8]
    # Amazon のリンクは調べ直しの対象外なので、件数が多くても閉じる一覧に入れない
    assert "researchable_count=1\nprocessed_issue_numbers=1,2\n" in gh_out.read_text(encoding="utf-8")


def test_link_reports_fetch_failure_is_not_zero_reports(monkeypatch):
    monkeypatch.setattr(links.subprocess, "run", lambda *a, **k: _done(code=1, err="401"))
    with pytest.raises(RuntimeError):
        links.fetch_issues_via_gh("o/r")


# ---------------------------------------------------------------- GitLab

def test_gitlab_auto_merge_waits_only_for_retryable_errors(monkeypatch):
    monkeypatch.setenv("GITLAB_API_TOKEN", "t")
    monkeypatch.setattr(gitlab_api.time, "sleep", lambda s: None)
    codes = []

    def call(self, path, data=None, method=None):
        code = codes.pop(0) if codes else 200
        if code != 200:
            raise gitlab_api.urllib.error.HTTPError("u", code, "", {}, None)
        return {}

    monkeypatch.setattr(gitlab_api.GitLab, "call", call)
    codes[:] = [405, 422]
    assert gitlab_api.GitLab().enable_auto_merge(1) is True
    codes[:] = [401]
    assert gitlab_api.GitLab().enable_auto_merge(1) is False
    codes[:] = [405] * 12
    assert gitlab_api.GitLab().enable_auto_merge(1) is False and codes == []
