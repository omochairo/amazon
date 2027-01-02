"""scripts/mine_experience.py unit tests (#3203 Phase 2)."""
from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import pytest
import requests

from scripts import mine_experience
from scripts.mine_experience import (
    TimingTracker,
    _USABLE_AS_MAP,
    _yahoo_rating_stats,
    extract_snippets,
    gather_antigravity,
    gather_threads,
    gather_third_party,
    gather_yahoo_aggregate,
    gather_youtube_opportunistic,
    mine_asin,
    resolve_product_identity,
    run,
    load_product_impressions,
    select_targets,
    write_experience,
)


@pytest.fixture(autouse=True)
def _ignore_real_source_status(monkeypatch):
    """実データの data/source_status.json を読ませない。

    select_targets / select_mining_targets は source_status_path を省くと既定の
    data/source_status.json を読む。日次の source status 更新でそこに
    material_requested が載ると、対象リストに実在の ASIN が混ざってテストが落ちる
    （amazon#12762）。パスを明示するテストはそのまま本物を通す。
    """
    real = mine_experience.writer_material_requests
    default = mine_experience.DEFAULT_SOURCE_STATUS
    monkeypatch.setattr(
        mine_experience,
        "writer_material_requests",
        lambda path=default: [] if pathlib.Path(path) == default else real(path),
    )


class _FakeResponse:
    def __init__(self, json_body=None, status=200, text=""):
        self._json = json_body
        self.status_code = status
        self.text = text

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"status {self.status_code}")

    def json(self):
        if self._json is None:
            raise ValueError("no json body")
        return self._json


class _FakeSession:
    """post()/get() をキューから返す fake session (audit_query_entailment のテストと同型)。"""

    def __init__(self, responses=None):
        self._responses = list(responses or [])
        self.calls = 0

    def _next(self):
        self.calls += 1
        resp = self._responses.pop(0)
        if isinstance(resp, Exception):
            raise resp
        return resp

    def post(self, url, json=None, params=None, timeout=None):
        return self._next()

    def get(self, url, headers=None, params=None, timeout=None):
        return self._next()


# --------------------------------------------------------------------------
# select_targets
# --------------------------------------------------------------------------

_COVERAGE_NOW = datetime(2026, 9, 16, tzinfo=timezone.utc)


def _iso_days_ago(days: float, now: datetime = _COVERAGE_NOW) -> str:
    return (now - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_experience_generated(base: pathlib.Path, asin: str, days_ago: float) -> None:
    d = base / asin
    d.mkdir(parents=True, exist_ok=True)
    (d / "experience.json").write_text(
        json.dumps({"generated_at": _iso_days_ago(days_ago)}), encoding="utf-8",
    )


def _write_article(articles_dir: pathlib.Path, asin: str, *, mtime_days_ago: float | None = None,
                    date_prefix: str = "2026-01-01") -> pathlib.Path:
    articles_dir.mkdir(parents=True, exist_ok=True)
    f = articles_dir / f"{date_prefix}-{asin}.json"
    f.write_text("{}", encoding="utf-8")
    if mtime_days_ago is not None:
        ts = (_COVERAGE_NOW - timedelta(days=mtime_days_ago)).timestamp()
        os.utime(f, (ts, ts))
    return f

def test_select_targets_merges_audit_and_rewrite_queue_and_dedupes(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    audit_dir = tmp_path / "data" / "analytics"
    audit_dir.mkdir(parents=True)
    (audit_dir / "answerability_audit.json").write_text(
        json.dumps({"pages": [{"asin": "B0FNM4Y35G"}, {"asin": "B0AAAAAAAA"}]}), encoding="utf-8"
    )
    queue_dir = tmp_path / "data" / "rewrite_queue"
    queue_dir.mkdir(parents=True)
    (queue_dir / "1.json").write_text(json.dumps({"asin": "B0AAAAAAAA"}), encoding="utf-8")  # dup
    (queue_dir / "2.json").write_text(json.dumps({"asin": "B0BBBBBBBB"}), encoding="utf-8")

    targets = select_targets(
        limit=0,
        audit_path=audit_dir / "answerability_audit.json",
        rewrite_queue_dir=queue_dir,
    )
    assert targets == ["B0FNM4Y35G", "B0AAAAAAAA", "B0BBBBBBBB"]


def test_select_targets_appends_explicit_asins(tmp_path):
    targets = select_targets(
        limit=0, asins=["B0EXPLICI1", "B0EXPLICI1"],
        audit_path=tmp_path / "missing.json",
        rewrite_queue_dir=tmp_path / "missing_dir",
        articles_dir=tmp_path / "articles_missing",
    )
    assert targets == ["B0EXPLICI1"]


def test_select_targets_respects_limit(tmp_path):
    targets = select_targets(
        limit=2, asins=["B0AAAAAAAA", "B0BBBBBBBB", "B0CCCCCCCC"],
        audit_path=tmp_path / "missing.json",
        rewrite_queue_dir=tmp_path / "missing_dir",
        articles_dir=tmp_path / "articles_missing",
    )
    assert targets == ["B0AAAAAAAA", "B0BBBBBBBB"]


def test_select_targets_ignores_malformed_asin(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    audit_dir = tmp_path / "data" / "analytics"
    audit_dir.mkdir(parents=True)
    (audit_dir / "answerability_audit.json").write_text(
        json.dumps({"pages": [{"asin": "not-an-asin"}, {"asin": "B0GOODGOOD"}]}), encoding="utf-8"
    )
    targets = select_targets(limit=0, audit_path=audit_dir / "answerability_audit.json",
                              rewrite_queue_dir=tmp_path / "missing_dir")
    assert targets == ["B0GOODGOOD"]


# --------------------------------------------------------------------------
# select_targets: 未採掘優先の並び (#4841)
# --------------------------------------------------------------------------

def _setup_queue(tmp_path: pathlib.Path, asins: list[str]) -> pathlib.Path:
    queue = tmp_path / "queue"
    queue.mkdir(exist_ok=True)
    for i, a in enumerate(asins):
        (queue / f"{i:03d}.json").write_text(json.dumps({"asin": a}), encoding="utf-8")
    return queue


def test_select_targets_skips_fresh_asin_when_limit_is_tight(tmp_path, monkeypatch):
    """generated_at が新しく、記事も更新されていない ASIN は limit 争いで負ける。"""
    monkeypatch.chdir(tmp_path)
    queue = _setup_queue(tmp_path, ["B0FRESH0AB", "B0NEVER0AB"])
    base = tmp_path / "per_asin"
    _write_experience_generated(base, "B0FRESH0AB", days_ago=5)

    targets = select_targets(
        limit=1, audit_path=tmp_path / "missing.json", rewrite_queue_dir=queue,
        base=base, articles_dir=tmp_path / "articles_missing", now=_COVERAGE_NOW,
    )
    assert targets == ["B0NEVER0AB"]


def test_select_targets_remines_when_article_rewritten_after_generated_at(tmp_path, monkeypatch):
    """generated_at 自体は新しくても、記事が後から更新されていれば再採掘対象になる。"""
    monkeypatch.chdir(tmp_path)
    queue = _setup_queue(tmp_path, ["B0FRESH0AB", "B0REWRITE1"])
    base = tmp_path / "per_asin"
    _write_experience_generated(base, "B0FRESH0AB", days_ago=5)
    _write_experience_generated(base, "B0REWRITE1", days_ago=5)
    articles_dir = tmp_path / "articles"
    _write_article(articles_dir, "B0FRESH0AB", mtime_days_ago=10)  # experience.json より前 = リライト無し
    _write_article(articles_dir, "B0REWRITE1", mtime_days_ago=1)    # experience.json より後 = リライト有り

    targets = select_targets(
        limit=1, audit_path=tmp_path / "missing.json", rewrite_queue_dir=queue,
        base=base, articles_dir=articles_dir, now=_COVERAGE_NOW,
    )
    assert targets == ["B0REWRITE1"]


def test_select_targets_remines_when_older_than_remine_after_days(tmp_path, monkeypatch):
    """記事の更新が無くても、generated_at が remine_after_days を超えていれば再採掘対象になる。"""
    monkeypatch.chdir(tmp_path)
    queue = _setup_queue(tmp_path, ["B0FRESH0AB", "B0STALE0AB"])
    base = tmp_path / "per_asin"
    _write_experience_generated(base, "B0FRESH0AB", days_ago=5)
    _write_experience_generated(base, "B0STALE0AB", days_ago=91)

    targets = select_targets(
        limit=1, audit_path=tmp_path / "missing.json", rewrite_queue_dir=queue,
        base=base, articles_dir=tmp_path / "articles_missing",
        remine_after_days=90, now=_COVERAGE_NOW,
    )
    assert targets == ["B0STALE0AB"]


def test_select_targets_prioritizes_unmined_pool_and_respects_limit(tmp_path, monkeypatch):
    """記事はあるが experience.json が無い ASIN (③) が④より優先され、limit を超えない。"""
    monkeypatch.chdir(tmp_path)
    queue = _setup_queue(tmp_path, ["B0FRESH0AB"])
    base = tmp_path / "per_asin"
    _write_experience_generated(base, "B0FRESH0AB", days_ago=5)
    articles_dir = tmp_path / "articles"
    _write_article(articles_dir, "B0FRESH0AB", mtime_days_ago=10)
    # 未採掘 (experience.json 無し) を3件用意。ASIN 降順で作るが結果は昇順で返るはず
    for asin in ["B0UNMINED3", "B0UNMINED1", "B0UNMINED2"]:
        _write_article(articles_dir, asin)

    targets = select_targets(
        limit=2, audit_path=tmp_path / "missing.json", rewrite_queue_dir=queue,
        base=base, articles_dir=articles_dir, now=_COVERAGE_NOW,
    )
    assert targets == ["B0UNMINED1", "B0UNMINED2"]


def test_select_targets_unmined_pool_is_newest_article_first(tmp_path, monkeypatch):
    """未採掘の残り (③) は公開日の新しい順に選ばれる (#6602 新着優先)。"""
    monkeypatch.chdir(tmp_path)
    articles_dir = tmp_path / "articles"
    _write_article(articles_dir, "B0OLDEST0A", date_prefix="2026-05-18")
    _write_article(articles_dir, "B0NEWEST0A", date_prefix="2026-09-16")
    _write_article(articles_dir, "B0MIDDLE0A", date_prefix="2026-07-01")

    targets = select_targets(
        limit=2, audit_path=tmp_path / "missing.json",
        rewrite_queue_dir=tmp_path / "queue_missing",
        base=tmp_path / "per_asin", articles_dir=articles_dir, now=_COVERAGE_NOW,
    )
    assert targets == ["B0NEWEST0A", "B0MIDDLE0A"]


def test_select_targets_unmined_pool_same_date_falls_back_to_asin_order(tmp_path, monkeypatch):
    """同じ公開日の中は ASIN 昇順。日ごとの流入が limit を超えても並びが揺れない。"""
    monkeypatch.chdir(tmp_path)
    articles_dir = tmp_path / "articles"
    for asin in ["B0SAMEDAY3", "B0SAMEDAY1", "B0SAMEDAY2"]:
        _write_article(articles_dir, asin, date_prefix="2026-09-16")
    _write_article(articles_dir, "B0OLDER001", date_prefix="2026-09-15")

    targets = select_targets(
        limit=0, audit_path=tmp_path / "missing.json",
        rewrite_queue_dir=tmp_path / "queue_missing",
        base=tmp_path / "per_asin", articles_dir=articles_dir, now=_COVERAGE_NOW,
    )
    assert targets == ["B0SAMEDAY1", "B0SAMEDAY2", "B0SAMEDAY3", "B0OLDER001"]


def _write_gsc_by_page(path: pathlib.Path, rows: list[tuple[str, str, int]]) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(
        json.dumps({"date": d, "page": f"https://navi.omcha.jp/products/{a.lower()}/",
                    "impressions": imp, "clicks": 0}) + "\n"
        for d, a, imp in rows
    ), encoding="utf-8")
    return path


def test_load_product_impressions_sums_window_ending_at_latest_date(tmp_path):
    """窓の終端はファイル中の最新日。窓より古い日・商品ページ以外・壊れた行は数えない。"""
    path = _write_gsc_by_page(tmp_path / "gsc.jsonl", [
        ("2026-10-25", "B0AAAAAAAA", 5),
        ("2026-09-28", "B0AAAAAAAA", 3),   # 28 日窓の初日 (10-25 から 27 日前)
        ("2026-09-27", "B0AAAAAAAA", 100), # 窓の外
        ("2026-10-20", "B0BBBBBBBB", 0),
    ])
    with path.open("a", encoding="utf-8") as f:
        f.write("not json\n")
        f.write(json.dumps({"date": "2026-10-25", "page": "https://navi.omcha.jp/toys-age-6/",
                            "impressions": 9}) + "\n")
    assert load_product_impressions(path) == {"B0AAAAAAAA": 8}
    assert load_product_impressions(tmp_path / "missing.jsonl") == {}


def test_select_targets_unmined_pool_new_then_impressions_then_rest(tmp_path, monkeypatch):
    """未採掘は 新着 (公開 7 日以内) → 検索表示の多い順 → 残り (公開日順)。"""
    monkeypatch.chdir(tmp_path)
    articles_dir = tmp_path / "articles"
    new_day = (_COVERAGE_NOW - timedelta(days=2)).date().isoformat()
    _write_article(articles_dir, "B0NEWART0A", date_prefix=new_day)
    _write_article(articles_dir, "B0LOWIMP0A", date_prefix="2026-05-01")
    _write_article(articles_dir, "B0HIGHIMPA", date_prefix="2026-04-01")
    _write_article(articles_dir, "B0NOIMP00A", date_prefix="2026-09-01")
    gsc = _write_gsc_by_page(tmp_path / "gsc.jsonl", [
        ("2026-10-25", "B0LOWIMP0A", 2),
        ("2026-10-25", "B0HIGHIMPA", 40),
        ("2026-10-25", "B0NEWART0A", 1),
    ])

    targets = select_targets(
        limit=0, audit_path=tmp_path / "missing.json",
        rewrite_queue_dir=tmp_path / "queue_missing",
        base=tmp_path / "per_asin", articles_dir=articles_dir, now=_COVERAGE_NOW,
        gsc_by_page_path=gsc,
    )
    assert targets == ["B0NEWART0A", "B0HIGHIMPA", "B0LOWIMP0A", "B0NOIMP00A"]


def test_select_targets_explicit_asins_bypass_freshness_rules(tmp_path, monkeypatch):
    """--asins は fresh でも limit 争いでも常に先頭で通る。"""
    monkeypatch.chdir(tmp_path)
    queue = _setup_queue(tmp_path, ["B0FRESH0AB", "B0NEVER0AB"])
    base = tmp_path / "per_asin"
    _write_experience_generated(base, "B0FRESH0AB", days_ago=5)

    targets = select_targets(
        limit=1, asins=["B0FRESH0AB"],
        audit_path=tmp_path / "missing.json", rewrite_queue_dir=queue,
        base=base, articles_dir=tmp_path / "articles_missing", now=_COVERAGE_NOW,
    )
    assert targets == ["B0FRESH0AB"]


def test_select_targets_is_deterministic_across_repeated_calls(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    queue = _setup_queue(tmp_path, ["B0FRESH0AB", "B0STALE0AB", "B0NEVER0AB"])
    base = tmp_path / "per_asin"
    _write_experience_generated(base, "B0FRESH0AB", days_ago=5)
    _write_experience_generated(base, "B0STALE0AB", days_ago=91)
    articles_dir = tmp_path / "articles"
    for asin in ["B0UNMINED2", "B0UNMINED1"]:
        _write_article(articles_dir, asin)

    kwargs = dict(
        limit=0, audit_path=tmp_path / "missing.json", rewrite_queue_dir=queue,
        base=base, articles_dir=articles_dir, now=_COVERAGE_NOW,
    )
    first = select_targets(**kwargs)
    second = select_targets(**kwargs)
    assert first == second
    assert first == [
        "B0NEVER0AB", "B0STALE0AB", "B0UNMINED1", "B0UNMINED2", "B0FRESH0AB",
    ]


# --------------------------------------------------------------------------
# アダプタ: secret 無しで skip すること
# --------------------------------------------------------------------------

def test_gather_threads_skips_without_token(monkeypatch):
    monkeypatch.delenv("THREADS_ACCESS_TOKEN", raising=False)
    assert gather_threads("商品名", token="") == []


def test_gather_third_party_empty_when_no_sources(tmp_path):
    base = tmp_path / "per_asin"
    (base / "B0XXXXXXXX").mkdir(parents=True)
    assert gather_third_party("B0XXXXXXXX", base=base, session=_FakeSession([])) == []


def test_gather_third_party_skips_search_result_urls(tmp_path):
    # #5490 案B: 検索結果ページを fetch しても体験談は取れない。収集側は塞いだが、
    # それ以前の行が store に残っている (2026-08-20 実測 498 行)。外部への無駄な
    # リクエストになるので、ここで落とす。_FakeSession は空キューなので、
    # 1 件でも fetch しようとすれば IndexError で落ちる = 呼んでいないことの証明。
    base = tmp_path / "per_asin"
    (base / "B0XXXXXXXX").mkdir(parents=True)
    (base / "B0XXXXXXXX" / "third_party_sources.json").write_text(
        json.dumps({"sources": [
            {"url": "https://search.kakaku.com/gravitrax", "host": "search.kakaku.com"},
            {"url": "https://www.biccamera.com/bc/category?q=x", "host": "biccamera.com"},
        ]}),
        encoding="utf-8",
    )
    session = _FakeSession([])
    assert gather_third_party("B0XXXXXXXX", base=base, session=session) == []
    assert session.calls == 0


def test_gather_yahoo_aggregate_empty_when_raw_dir_missing(tmp_path):
    candidates, stats = gather_yahoo_aggregate("B0XXXXXXXX", raw_dir=tmp_path / "nope")
    assert candidates == []
    assert stats == {"count": 0, "average": 0.0, "distribution": {}}


# --------------------------------------------------------------------------
# gather_antigravity: dbus-run-session -- agy --print のヘッドレス実行
# --------------------------------------------------------------------------

class _FakeCompletedProcess:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def test_gather_antigravity_builds_candidate_on_success(monkeypatch):
    captured = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return _FakeCompletedProcess(returncode=0, stdout="口コミ要約テキスト\n")

    monkeypatch.setattr("scripts.mine_experience.subprocess.run", fake_run)
    result = gather_antigravity("商品名", "ブランド")
    assert len(result) == 1
    assert result[0]["text"] == "口コミ要約テキスト"
    assert result[0]["source_type"] == "antigravity"
    assert result[0]["source_url"] == ""
    assert captured["cmd"][:3] == ["dbus-run-session", "--", "agy"]
    # #6539 の罠回避形: --model が先、prompt は --print= に添付
    assert captured["cmd"][3:5] == ["--model", mine_experience.DEFAULT_ANTIGRAVITY_MODEL]
    assert captured["cmd"][5].startswith("--print=")
    assert "商品名" in captured["cmd"][5]
    assert "ブランド" in captured["cmd"][5]


def test_build_antigravity_argv_puts_model_before_print():
    """`agy --print <prompt> --model X` は --model 以降を prompt に食われる (#6539)。

    draft_sns_reply.build_agy_argv と同じ形にそろっていることを固定する。
    """
    argv = mine_experience.build_antigravity_argv("要約して", "gemini-3.8-flash-medium")
    assert argv == ["agy", "--model", "gemini-3.8-flash-medium", "--print=要約して"]


def test_build_antigravity_argv_omits_model_when_none():
    assert mine_experience.build_antigravity_argv("要約して", None) == ["agy", "--print=要約して"]
    assert mine_experience.build_antigravity_argv("要約して", "") == ["agy", "--print=要約して"]


def test_gather_antigravity_model_is_pinned_not_cli_default():
    """--model 無し (= agy CLI の既定) に戻さない。

    既定モデルは agy の更新で黙って動き、`--output-format json` の応答にモデル名が
    入らないので本番からは何に乗っているか観測できない。実測 (bench_agy_model.py)
    で選んだ値をピンする。
    """
    assert mine_experience.DEFAULT_ANTIGRAVITY_MODEL


def test_gather_antigravity_honours_env_override(monkeypatch):
    captured = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        return _FakeCompletedProcess(returncode=0, stdout="ok")

    monkeypatch.setattr("scripts.mine_experience.subprocess.run", fake_run)
    monkeypatch.setenv("ANTIGRAVITY_MODEL", "gemini-3.1-pro-high")
    gather_antigravity("商品名", "ブランド")
    assert "gemini-3.1-pro-high" in captured["cmd"]


def test_gather_antigravity_explicit_model_beats_env(monkeypatch):
    captured = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        return _FakeCompletedProcess(returncode=0, stdout="ok")

    monkeypatch.setattr("scripts.mine_experience.subprocess.run", fake_run)
    monkeypatch.setenv("ANTIGRAVITY_MODEL", "gemini-3.1-pro-high")
    gather_antigravity("商品名", "ブランド", model="gemini-3.8-flash-low")
    assert "gemini-3.8-flash-low" in captured["cmd"]
    assert "gemini-3.1-pro-high" not in captured["cmd"]


def test_gather_antigravity_skips_when_command_not_found(monkeypatch):
    def fake_run(cmd, **kwargs):
        raise FileNotFoundError("agy not found")

    monkeypatch.setattr("scripts.mine_experience.subprocess.run", fake_run)
    assert gather_antigravity("商品名", "ブランド") == []


def test_gather_antigravity_skips_when_every_attempt_is_empty(monkeypatch):
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return _FakeCompletedProcess(returncode=0, stdout="   \n", stderr="")

    monkeypatch.setattr("scripts.mine_experience.subprocess.run", fake_run)
    assert gather_antigravity("商品名", "ブランド", sleeper=lambda _s: None) == []
    # 初回 + _MAX_EXTRA_RETRIES 回まで粘ってから諦める
    assert len(calls) == mine_experience._MAX_EXTRA_RETRIES + 1


def test_gather_antigravity_retries_empty_response_then_succeeds(monkeypatch):
    """agy は exit 0 / status SUCCESS のまま空文字を返すことがある (#6578 実測)。

    ここを skip で握ると **レーンは緑のまま体験談だけが入って来ない**。
    静かな欠落なので、空応答だけはリトライする。
    """
    outs = ["", "  \n", "口コミ要約テキスト\n"]
    slept = []

    def fake_run(cmd, **kwargs):
        return _FakeCompletedProcess(returncode=0, stdout=outs.pop(0))

    monkeypatch.setattr("scripts.mine_experience.subprocess.run", fake_run)
    result = gather_antigravity("商品名", "ブランド", sleeper=slept.append)
    assert len(result) == 1
    assert result[0]["text"] == "口コミ要約テキスト"
    assert slept == [mine_experience._RETRY_SLEEP_SECONDS] * 2


def test_gather_antigravity_does_not_retry_timeout(monkeypatch):
    """timeout のリトライは 1 回 120s を積み増すだけなので割に合わない。"""
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=kwargs.get("timeout", 120))

    monkeypatch.setattr("scripts.mine_experience.subprocess.run", fake_run)
    assert gather_antigravity("商品名", "ブランド", sleeper=lambda _s: None) == []
    assert len(calls) == 1


def test_gather_antigravity_does_not_retry_nonzero_exit(monkeypatch):
    """非ゼロ終了は認証・PATH 等リトライで直らない類が主。"""
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return _FakeCompletedProcess(returncode=1, stdout="", stderr="boom")

    monkeypatch.setattr("scripts.mine_experience.subprocess.run", fake_run)
    assert gather_antigravity("商品名", "ブランド", sleeper=lambda _s: None) == []
    assert len(calls) == 1


# --------------------------------------------------------------------------
# AgyCircuitBreaker: agy が連続で何も返さない run で時間を払い続けない (#6602)
# --------------------------------------------------------------------------

def _always_empty(calls, stderr=""):
    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return _FakeCompletedProcess(returncode=0, stdout="", stderr=stderr)
    return fake_run


def test_breaker_trips_after_threshold_and_stops_spawning_agy(monkeypatch, capsys):
    """2026-09-11〜13 の再現: 全商品で空応答 → 1 商品 3 回ずつ払い続けて timeout。

    閾値に達したら、以降の商品では subprocess を 1 回も起こさない。
    """
    calls = []
    monkeypatch.setattr("scripts.mine_experience.subprocess.run", _always_empty(calls))
    breaker = mine_experience.AgyCircuitBreaker(threshold=3)
    per_product = mine_experience._MAX_EXTRA_RETRIES + 1

    for _ in range(3):
        assert gather_antigravity("商品名", "ブランド", sleeper=lambda _s: None, breaker=breaker) == []
    assert breaker.tripped
    assert len(calls) == 3 * per_product

    for _ in range(15):
        assert gather_antigravity("商品名", "ブランド", sleeper=lambda _s: None, breaker=breaker) == []
    assert len(calls) == 3 * per_product  # 増えていない
    assert breaker.summary() == {
        "ok": 0, "failed": 3, "errored": 0, "skipped_by_breaker": 15, "tripped": True,
    }
    # 黙って緑にしない: annotation は開いたときに 1 回だけ
    assert capsys.readouterr().out.count("::warning title=agy circuit breaker::") == 1


def test_breaker_does_not_trip_on_scattered_failures(monkeypatch):
    """正常な日にも空応答は散発する (直近 7 run で最大 2 連続)。それで止めない。"""
    outcomes = iter(["", "", "", "ok", "", "", "", "", "", "", "ok", "", "", ""])

    def fake_run(cmd, **kwargs):
        return _FakeCompletedProcess(returncode=0, stdout=next(outcomes))

    monkeypatch.setattr("scripts.mine_experience.subprocess.run", fake_run)
    breaker = mine_experience.AgyCircuitBreaker(threshold=3)
    # 商品ごと: 失敗 / 成功 / 失敗 / 失敗 / 成功 / 失敗 (失敗 = 3 回とも空)
    results = [
        gather_antigravity("商品名", "ブランド", sleeper=lambda _s: None, breaker=breaker)
        for _ in range(6)
    ]
    assert [bool(r) for r in results] == [False, True, False, False, True, False]
    assert not breaker.tripped
    assert breaker.summary()["ok"] == 2
    assert breaker.summary()["failed"] == 4


def test_breaker_counts_timeout_but_not_fast_failures(monkeypatch):
    """timeout は時間を払うので数える。非ゼロ終了・PATH に無いは即座に返るので数えない。"""
    breaker = mine_experience.AgyCircuitBreaker(threshold=2)

    def nonzero(cmd, **kwargs):
        return _FakeCompletedProcess(returncode=1, stderr="boom")

    monkeypatch.setattr("scripts.mine_experience.subprocess.run", nonzero)
    for _ in range(5):
        gather_antigravity("商品名", "ブランド", sleeper=lambda _s: None, breaker=breaker)
    assert not breaker.tripped
    assert breaker.failed == 0
    assert breaker.errored == 5  # 止めないが、summary には残す

    def timeout(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=120)

    monkeypatch.setattr("scripts.mine_experience.subprocess.run", timeout)
    for _ in range(2):
        gather_antigravity("商品名", "ブランド", sleeper=lambda _s: None, breaker=breaker)
    assert breaker.tripped


def test_breaker_trips_immediately_on_quota_exhaustion(monkeypatch, capsys):
    """2026-09-29 の再現: quota 切れで全商品が exit 3。

    非ゼロ終了は連続失敗に数えないので、以前は breaker が開かず summary も
    `failed 0` のまま緑で終わった。quota 切れは run の間に戻らないので 1 回で開く。
    """
    calls = []
    stderr = (
        "error: Individual quota reached. Please upgrade your subscription to "
        'increase your limits. Resets in 11h18m3s.\nAGY_ERROR: {"short_error":'
        '"RESOURCE_EXHAUSTED (code 429): Individual quota reached."}'
    )

    def quota(cmd, **kwargs):
        calls.append(cmd)
        return _FakeCompletedProcess(returncode=3, stderr=stderr)

    monkeypatch.setattr("scripts.mine_experience.subprocess.run", quota)
    breaker = mine_experience.AgyCircuitBreaker(threshold=3)
    for _ in range(10):
        assert gather_antigravity("商品名", "ブランド", sleeper=lambda _s: None, breaker=breaker) == []
    assert len(calls) == 1
    assert breaker.summary() == {
        "ok": 0, "failed": 0, "errored": 1, "skipped_by_breaker": 9, "tripped": True,
    }
    out = capsys.readouterr().out
    assert out.count("::warning title=agy circuit breaker::") == 1
    assert "quota" in out


_MODEL_GONE_STDERR = (
    'error: invalid model selection (--model "gemini-3.8-flash-low" --effort ""): '
    "model gemini-3.8-flash-low is not recognized as a known model or custom model "
    "in settings\nAvailable models:\n  Gemini 4 Hydrogen (High)\n"
)


def test_breaker_trips_immediately_when_model_name_is_gone(monkeypatch, capsys):
    """2026-11 末の再現: ピンしたモデル名が agy から消え、全商品が exit 1 で即失敗。

    非ゼロ終了は連続失敗に数えないので breaker が開かず、warning も出ないまま
    antigravity の素材だけが 0 件になっていた。設定を直すまで戻らないので 1 回で開く。
    """
    calls = []

    def gone(cmd, **kwargs):
        calls.append(cmd)
        return _FakeCompletedProcess(returncode=1, stderr=_MODEL_GONE_STDERR)

    monkeypatch.setattr("scripts.mine_experience.subprocess.run", gone)
    breaker = mine_experience.AgyCircuitBreaker(threshold=3)
    for _ in range(5):
        assert gather_antigravity("商品名", "ブランド", sleeper=lambda _s: None, breaker=breaker) == []
    assert len(calls) == 1
    assert breaker.summary()["tripped"] is True
    assert breaker.summary()["skipped_by_breaker"] == 4
    out = capsys.readouterr().out
    assert out.count("::warning title=agy circuit breaker::") == 1
    assert "agy models" in out


def test_breaker_stays_closed_on_other_nonzero_exit(monkeypatch):
    def other(cmd, **kwargs):
        return _FakeCompletedProcess(returncode=1, stderr="error: something transient")

    monkeypatch.setattr("scripts.mine_experience.subprocess.run", other)
    breaker = mine_experience.AgyCircuitBreaker(threshold=3)
    for _ in range(3):
        gather_antigravity("商品名", "ブランド", sleeper=lambda _s: None, breaker=breaker)
    assert breaker.tripped is False
    assert breaker.summary()["errored"] == 3


def test_agy_outcome_labels_nonzero_exit_as_errored():
    before = {"ok": 0, "failed": 0, "errored": 0, "skipped_by_breaker": 0}
    after = dict(before, errored=1)
    assert mine_experience._agy_outcome(before, after) == "errored"
    assert mine_experience._agy_outcome(before, dict(before)) == "unavailable"


def test_empty_response_logs_agy_stderr(monkeypatch, caplog):
    """exit 0 の空応答でも agy は理由を stderr に書く。run ログから原因を辿れるようにする。"""
    calls = []
    reason = 'jetski: no output produced — a tool required the "command" permission'
    monkeypatch.setattr("scripts.mine_experience.subprocess.run", _always_empty(calls, stderr=reason))
    with caplog.at_level("WARNING", logger=mine_experience.logger.name):
        gather_antigravity("商品名", "ブランド", sleeper=lambda _s: None)
    assert any("command" in r.getMessage() and "空応答" in r.getMessage() for r in caplog.records)


def test_gather_antigravity_without_breaker_is_unchanged(monkeypatch):
    """bench (bench_agy_model / bench_snippet_yield) は breaker を渡さない。挙動を変えない。"""
    calls = []
    monkeypatch.setattr("scripts.mine_experience.subprocess.run", _always_empty(calls))
    for _ in range(5):
        gather_antigravity("商品名", "ブランド", sleeper=lambda _s: None)
    assert len(calls) == 5 * (mine_experience._MAX_EXTRA_RETRIES + 1)


def test_run_shares_one_breaker_across_asins_and_reports_it(tmp_path, monkeypatch):
    import scripts.mine_experience as mod
    seen = []

    def fake_mine_asin(asin, **kw):
        seen.append(kw["agy_breaker"])
        return None

    monkeypatch.setattr(mod, "mine_asin", fake_mine_asin)
    summary = mod.run(["B0AAAAAAAA1", "B0AAAAAAAA2"], base=tmp_path / "per_asin")
    assert seen[0] is seen[1]
    assert summary["agy"] == {
        "ok": 0, "failed": 0, "errored": 0, "skipped_by_breaker": 0, "tripped": False,
    }


# --------------------------------------------------------------------------
# gather_threads
# --------------------------------------------------------------------------

def test_gather_threads_builds_candidates():
    body = {"data": [
        {"id": "1", "text": "買ってよかった", "permalink": "https://threads.net/p/1"},
        {"id": "2", "text": "", "permalink": "https://threads.net/p/2"},  # 空テキストは捨てる
    ]}
    session = _FakeSession([_FakeResponse(body)])
    result = gather_threads("商品名", token="tok", session=session)
    assert len(result) == 1
    assert result[0]["source_type"] == "threads"
    assert result[0]["source_url"] == "https://threads.net/p/1"


def test_gather_threads_skips_on_permission_error():
    session = _FakeSession([_FakeResponse(status=403, text="missing threads_keyword_search")])
    result = gather_threads("商品名", token="tok", session=session)
    assert result == []


# --------------------------------------------------------------------------
# _yahoo_rating_stats
# --------------------------------------------------------------------------

def test_yahoo_rating_stats_computes_distribution():
    reviews = [{"rating": 5}, {"rating": 5}, {"rating": 3}, {"rating": "not a number"}]
    stats = _yahoo_rating_stats(reviews)
    assert stats["count"] == 3
    assert stats["average"] == pytest.approx((5 + 5 + 3) / 3, rel=1e-3)
    assert stats["distribution"] == {"5": 2, "3": 1}


def test_yahoo_rating_stats_empty():
    assert _yahoo_rating_stats([]) == {"count": 0, "average": 0.0, "distribution": {}}


def test_gather_yahoo_aggregate_reads_raw_dir(tmp_path):
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    (raw_dir / "B0XXXXXXXX.json").write_text(json.dumps({
        "asin": "B0XXXXXXXX", "fetched_at": "2026-07-01T00:00:00Z",
        "reviews": [{"rating": 4, "title": "良い", "body": "満足しています", "posted_at": "2026-06-01"}],
    }), encoding="utf-8")
    candidates, stats = gather_yahoo_aggregate("B0XXXXXXXX", raw_dir=raw_dir)
    assert len(candidates) == 1
    assert candidates[0]["source_type"] == "yahoo_review_aggregate"
    assert candidates[0]["source_url"] == ""
    assert "満足しています" in candidates[0]["text"]
    assert stats["count"] == 1


def test_gather_yahoo_aggregate_prefers_api_review_for_rating_stats(tmp_path):
    """新形式: rating_stats は itemSearch v3 の api_review (rate/count 確定値) 優先。
    distribution はクロール本文があるときだけ補われる。"""
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    (raw_dir / "B0APIREV01.json").write_text(json.dumps({
        "asin": "B0APIREV01", "jan_code": "4901234567890",
        "fetched_at": "2026-07-01T00:00:00Z",
        "api_review": {"rate": 4.35, "count": 12, "url": "https://x/review"},
        "reviews": [{"rating": 5, "title": "t", "body": "良かったです", "posted_at": "2026-06-01"}],
    }), encoding="utf-8")
    candidates, stats = gather_yahoo_aggregate("B0APIREV01", raw_dir=raw_dir)
    assert stats["count"] == 12          # API 由来 (本文は 1 件でも count は 12)
    assert stats["average"] == 4.35      # API 由来
    assert stats["distribution"] == {"5": 1}  # 本文由来の補完
    assert len(candidates) == 1


def test_gather_yahoo_aggregate_api_review_only_no_snippets(tmp_path):
    """reviews が空でも api_review があれば rating_stats を出す (candidates は 0 件)。"""
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    (raw_dir / "B0APIONLY1.json").write_text(json.dumps({
        "asin": "B0APIONLY1", "jan_code": "4900000000000",
        "fetched_at": "2026-07-01T00:00:00Z",
        "api_review": {"rate": 3.9, "count": 8, "url": "https://x/review"},
        "reviews": [],
    }), encoding="utf-8")
    candidates, stats = gather_yahoo_aggregate("B0APIONLY1", raw_dir=raw_dir)
    assert candidates == []
    assert stats == {"count": 8, "average": 3.9, "distribution": {}}


# --------------------------------------------------------------------------
# extract_snippets: entailment 判定 + usable_as コード側固定割当
# --------------------------------------------------------------------------

@pytest.mark.parametrize("source_type,expected_usable_as", sorted(_USABLE_AS_MAP.items()))
def test_extract_snippets_assigns_usable_as_by_source_type(source_type, expected_usable_as):
    inner = json.dumps({
        "entailed": True,
        "snippets": [{"aspect": "体験談", "text": "使ってみて良かったという内容の要約文です", "confidence": "high"}],
    })
    session = _FakeSession([_FakeResponse({"response": inner})])
    candidate = {"text": "本文", "source_type": source_type, "source_url": "https://example.com"}
    snippets = extract_snippets(candidate, "商品名", "ブランド", "http://ollama", "gemma4",
                                 session, sleeper=lambda s: None)
    assert len(snippets) == 1
    assert snippets[0]["usable_as"] == expected_usable_as
    assert snippets[0]["source_type"] == source_type


def test_extract_snippets_discards_when_not_entailed():
    inner = json.dumps({"entailed": False, "snippets": []})
    session = _FakeSession([_FakeResponse({"response": inner})])
    candidate = {"text": "無関係の文章", "source_type": "blog", "source_url": ""}
    result = extract_snippets(candidate, "商品名", "ブランド", "http://ollama", "gemma4",
                               session, sleeper=lambda s: None)
    assert result == []


def test_extract_snippets_empty_text_returns_empty():
    candidate = {"text": "", "source_type": "blog", "source_url": ""}
    result = extract_snippets(candidate, "商品名", "ブランド", "http://ollama", "gemma4",
                               _FakeSession([]), sleeper=lambda s: None)
    assert result == []


def test_extract_snippets_gives_up_after_retries_and_returns_empty():
    candidate = {"text": "本文", "source_type": "blog", "source_url": ""}
    session = _FakeSession([
        requests.ConnectionError("boom1"),
        requests.ConnectionError("boom2"),
        requests.ConnectionError("boom3"),
    ])
    result = extract_snippets(candidate, "商品名", "ブランド", "http://ollama", "gemma4",
                               session, sleeper=lambda s: None)
    assert result == []


# --------------------------------------------------------------------------
# resolve_product_identity
# --------------------------------------------------------------------------

def test_resolve_product_identity_missing_returns_empty(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    title, product_name, brand = resolve_product_identity("B0NOTFOUND1", base=tmp_path / "per_asin")
    assert (title, product_name, brand) == ("", "", "")


# --------------------------------------------------------------------------
# mine_asin / write_experience / run: 出力スキーマと 0 件時に書かないこと
# --------------------------------------------------------------------------

def test_mine_asin_returns_none_when_no_candidates(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    data_dir = tmp_path / "data" / "raw"
    data_dir.mkdir(parents=True)
    (data_dir / "amazon.json").write_text(json.dumps({"items": [
        {"asin": "B0NOSOURCE1", "title": "テスト商品 テストブランド"},
    ]}), encoding="utf-8")
    base = data_dir / "per_asin"
    (base / "B0NOSOURCE1").mkdir(parents=True)
    monkeypatch.delenv("THREADS_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("EXPERIENCE_RAW_DIR", raising=False)

    def fake_run(cmd, **kwargs):
        raise FileNotFoundError("agy not found")

    monkeypatch.setattr("scripts.mine_experience.subprocess.run", fake_run)

    payload = mine_asin("B0NOSOURCE1", base=base, session=_FakeSession([]))
    assert payload is None


def test_mine_asin_builds_expected_schema(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    data_dir = tmp_path / "data" / "raw"
    data_dir.mkdir(parents=True)
    (data_dir / "amazon.json").write_text(json.dumps({"items": [
        {"asin": "B0WITHBLOG1", "title": "テスト商品 テストブランド"},
    ]}), encoding="utf-8")
    base = data_dir / "per_asin"
    asin_dir = base / "B0WITHBLOG1"
    asin_dir.mkdir(parents=True)
    (asin_dir / "third_party_sources.json").write_text(json.dumps({
        "sources": [{"url": "https://blog.example.com/review", "title": "レビュー", "snippet": "s"}],
    }), encoding="utf-8")
    monkeypatch.delenv("THREADS_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("EXPERIENCE_RAW_DIR", raising=False)

    def fake_run(cmd, **kwargs):
        raise FileNotFoundError("agy not found")

    monkeypatch.setattr("scripts.mine_experience.subprocess.run", fake_run)

    fetch_resp = _FakeResponse(text="<html><body>実際に使ってみたレビュー本文です</body></html>")
    inner = json.dumps({
        "entailed": True,
        "snippets": [{"aspect": "体験談", "text": "使い心地が良いという要約テキストです", "confidence": "high"}],
    })
    gemma_resp = _FakeResponse({"response": inner})
    check_resp = _FakeResponse({"response": "{}"})  # 別の商品の話が混ざっていないかの見直し
    session = _FakeSession([fetch_resp, gemma_resp, check_resp])

    payload = mine_asin("B0WITHBLOG1", base=base, session=session)
    assert payload is not None
    assert payload["asin"] == "B0WITHBLOG1"
    assert "generated_at" in payload
    assert "model" in payload
    assert payload["snippets"][0]["source_type"] == "blog"
    assert payload["snippets"][0]["usable_as"] == "quote"
    assert payload["rating_stats"] == {"yahoo": {"count": 0, "average": 0.0, "distribution": {}}}


def test_write_experience_writes_file(tmp_path):
    base = tmp_path / "per_asin"
    payload = {"asin": "B0WRITE0001", "generated_at": "now", "model": "m", "snippets": [], "rating_stats": {}}
    out_path = write_experience("B0WRITE0001", payload, base=base)
    assert out_path.exists()
    assert json.loads(out_path.read_text(encoding="utf-8"))["asin"] == "B0WRITE0001"


def test_run_does_not_write_when_mine_asin_returns_none(tmp_path, monkeypatch):
    import scripts.mine_experience as mod
    monkeypatch.setattr(mod, "mine_asin", lambda asin, **kw: None)
    base = tmp_path / "per_asin"
    summary = mod.run(["B0EMPTY0001"], base=base)
    assert summary["written"] == 0
    assert summary["skipped"] == 1
    assert not (base / "B0EMPTY0001").exists()


def test_run_writes_when_mine_asin_returns_payload(tmp_path, monkeypatch):
    import scripts.mine_experience as mod
    payload = {"asin": "B0FULL00001", "generated_at": "now", "model": "m",
               "snippets": [{"aspect": "体験談", "text": "t", "source_type": "blog",
                              "source_url": "", "usable_as": "quote", "confidence": "high"}],
               "rating_stats": {"yahoo": {"count": 0, "average": 0.0, "distribution": {}}}}
    monkeypatch.setattr(mod, "mine_asin", lambda asin, **kw: payload)
    base = tmp_path / "per_asin"
    summary = mod.run(["B0FULL00001"], base=base)
    assert summary["written"] == 1
    out_path = base / "B0FULL00001" / "experience.json"
    assert out_path.exists()
    written = json.loads(out_path.read_text(encoding="utf-8"))
    assert written["snippets"][0]["usable_as"] == "quote"


def test_run_dry_run_writes_nothing(tmp_path, monkeypatch):
    import scripts.mine_experience as mod
    called = []
    monkeypatch.setattr(mod, "mine_asin", lambda asin, **kw: called.append(asin))
    base = tmp_path / "per_asin"
    summary = mod.run(["B0DRYRUN001"], base=base, dry_run=True)
    assert called == []
    assert summary["written"] == 0
    assert not base.exists() or not any(base.iterdir())


# --------------------------------------------------------------------------
# 出典 URL の収集 (#6588)
# --------------------------------------------------------------------------

class _UrlResp:
    def __init__(self, status, url):
        self.status_code = status
        self.url = url


class _UrlSession:
    """URL -> (status, final_url) の対応表で GET を模す。"""

    def __init__(self, table):
        self.table = table
        self.calls = []

    def get(self, url, timeout=None, allow_redirects=None, headers=None):
        self.calls.append(url)
        entry = self.table[url]
        if isinstance(entry, Exception):
            raise entry
        return _UrlResp(*entry)


def test_build_antigravity_prompt_asks_for_both_caveats_and_urls():
    """どちらが欠けても #6588 の実測前提が崩れる。

    出典 URL だけ足すと注意点が押し出され (balance 0.56 -> 0.11)、
    注意点だけ足しても出所は辿れないまま。
    """
    p = mine_experience.build_antigravity_prompt("ケルチェッティ", "ボーネルンド")
    assert "注意点" in p
    assert "出典" in p
    assert "作文" in p
    # 「原文のまま抜粋」は書かない。read_url が headless で auto-deny され空応答になる
    assert "抜粋" not in p


def test_extract_urls_strips_trailing_punctuation():
    text = "* 好評です。出典: https://item.rakuten.co.jp/a/1/\n* [店](https://ec.example.jp/g/2/)、他。"
    assert mine_experience.extract_urls(text) == [
        "https://item.rakuten.co.jp/a/1/",
        "https://ec.example.jp/g/2/",
    ]


def test_strip_urls_removes_url_and_its_label():
    text = "* 連動が好評です。 出典: https://item.rakuten.co.jp/a/1/\n* 注意点もあります。"
    assert mine_experience.strip_urls(text) == "* 連動が好評です。\n* 注意点もあります。"


def test_is_self_domain_covers_subdomains_only():
    assert mine_experience.is_self_domain("https://navi.omcha.jp/products/x/") is True
    assert mine_experience.is_self_domain("https://omcha.jp/a/") is True
    assert mine_experience.is_self_domain("https://home.omcha.jp/a/") is True
    # suffix 一致で他人のドメインを巻き込まない
    assert mine_experience.is_self_domain("https://notomcha.jp/a/") is False
    assert mine_experience.is_self_domain("https://omcha.jp.evil.com/a/") is False


def test_resolve_source_urls_drops_self_dead_and_search_pages(monkeypatch):
    """probe (#6588) で実際に返ってきた 4 種をそのまま並べる。"""
    table = {
        # 生きている実ページ → 残す
        "https://a.example.jp/1": (200, "https://a.example.jp/1"),
        # 自社記事 → 循環になるので落とす
        "https://navi.omcha.jp/products/b00000dmd2/": (
            200, "https://navi.omcha.jp/products/b00000dmd2/"),
        # 作文された URL → 404 で落とす
        "https://item.rakuten.co.jp/babybus/5014/": (
            404, "https://item.rakuten.co.jp/babybus/5014/"),
        # 検索結果ページ → 体験談が載っていないので落とす (#5490 案B)
        "https://search.rakuten.co.jp/search/mall/x/": (
            200, "https://search.rakuten.co.jp/search/mall/x/"),
    }
    text = "\n".join(f"* 行 出典: {u}" for u in table)
    got = mine_experience.resolve_source_urls(text, session=_UrlSession(table))
    assert got == ["https://a.example.jp/1"]


def test_resolve_source_urls_follows_grounding_redirect(monkeypatch):
    """Gemini は実 URL でなく不透明なリダイレクト URL を返す。解決先を保存する。"""
    src = (f"https://{mine_experience.GROUNDING_REDIRECT_HOST}"
           f"{mine_experience.GROUNDING_REDIRECT_PATH}AUZIYQ-abc")
    final = "https://product.rakuten.co.jp/product/-/147c/"
    got = mine_experience.resolve_source_urls(
        f"* 行 出典: {src}", session=_UrlSession({src: (200, final)}))
    # 保存するのはリダイレクト URL ではなく解決先。前者は後から辿れる保証が無い
    assert got == [final]


def test_resolve_source_urls_survives_network_failure():
    """ネットワークが死んでも素材そのものは残す (URL だけ捨てる)。"""
    src = "https://a.example.jp/1"
    got = mine_experience.resolve_source_urls(
        f"* 行 出典: {src}", session=_UrlSession({src: requests.ConnectionError("boom")}))
    assert got == []


def test_resolve_source_urls_caps_and_dedupes():
    table = {f"https://a.example.jp/{i}": (200, "https://a.example.jp/same") for i in range(9)}
    text = "\n".join(f"* 行 出典: {u}" for u in table)
    got = mine_experience.resolve_source_urls(text, session=_UrlSession(table), max_urls=3)
    assert got == ["https://a.example.jp/same"]  # 解決先が同じなら 1 本に畳む


def test_gather_antigravity_attaches_source_urls_and_strips_them_from_text(monkeypatch):
    """本文は gemma に渡すので URL を除く。出所は source_urls に持つ。"""
    live = "https://a.example.jp/1"
    out = f"* 連動が好評です。 出典: {live}\n* 組み立てが難しいという指摘もあります。"

    monkeypatch.setattr(
        "scripts.mine_experience.subprocess.run",
        lambda cmd, **kw: _FakeCompletedProcess(returncode=0, stdout=out))
    result = gather_antigravity(
        "商品名", "ブランド", session=_UrlSession({live: (200, live)}))

    assert len(result) == 1
    assert result[0]["source_urls"] == [live]
    assert "http" not in result[0]["text"]
    assert "連動が好評です。" in result[0]["text"]
    # 合成要約なので行ごとの帰属は名乗らない (偽の精度を持たせない)
    assert result[0]["source_url"] == ""


def test_extract_snippets_propagates_source_urls(monkeypatch):
    """出所は snippet まで届かないと監査に使えない。"""
    payload = {"response": json.dumps({
        "entailed": True,
        "snippets": [{"aspect": "durability", "text": "丈夫だという声がある", "confidence": "high"}],
    })}
    session = _FakeSession([_FakeResponse(json_body=payload)])
    candidate = {
        "text": "丈夫だという声があります。",
        "source_type": "antigravity",
        "source_url": "",
        "source_urls": ["https://a.example.jp/1", "https://b.example.jp/2"],
    }
    out = extract_snippets(candidate, "商品名", "ブランド", "http://x", "m", session)
    assert len(out) == 1
    assert out[0]["source_urls"] == ["https://a.example.jp/1", "https://b.example.jp/2"]
    assert out[0]["usable_as"] == "paraphrase"


def test_extract_snippets_defaults_source_urls_for_other_lanes(monkeypatch):
    """出典 URL を返さないレーンでもキーは在る (読み手が分岐しなくて済む)。"""
    payload = {"response": json.dumps({
        "entailed": True,
        "snippets": [{"aspect": "durability", "text": "丈夫", "confidence": "high"}],
    })}
    session = _FakeSession([_FakeResponse(json_body=payload)])
    out = extract_snippets(
        {"text": "丈夫です。", "source_type": "blog", "source_url": "https://blog.example.jp/1"},
        "商品名", "ブランド", "http://x", "m", session)
    assert out[0]["source_urls"] == []
    assert out[0]["source_url"] == "https://blog.example.jp/1"


def test_gather_antigravity_falls_back_when_dbus_missing(monkeypatch):
    """手元検証用の Windows には dbus-run-session が無い。

    本番 (K8 Linux) は dbus 経由が正なので、そちらを先に試す順序は崩さない。
    """
    tried = []

    def fake_run(cmd, **kwargs):
        tried.append(cmd[0])
        if cmd[0] == "dbus-run-session":
            raise FileNotFoundError("dbus-run-session")
        return _FakeCompletedProcess(returncode=0, stdout="口コミ要約テキスト")

    monkeypatch.setattr("scripts.mine_experience.subprocess.run", fake_run)
    result = gather_antigravity("商品名", "ブランド")
    assert len(result) == 1
    assert tried == ["dbus-run-session", "agy"]


def test_gather_antigravity_skips_when_neither_command_exists(monkeypatch):
    def fake_run(cmd, **kwargs):
        raise FileNotFoundError(cmd[0])

    monkeypatch.setattr("scripts.mine_experience.subprocess.run", fake_run)
    assert gather_antigravity("商品名", "ブランド", sleeper=lambda _s: None) == []


# --------------------------------------------------------------------------
# Yahoo レビューは 1 candidate にまとめる (#6602 P1)
# --------------------------------------------------------------------------
#
# 以前は 1 レビュー = 1 candidate = gemma 1 コールだった。実測で per_review は
# 4 ASIN 中 3 ASIN で不満を 1 件も拾えず (Yahoo は 97% が 4 星以上)、
# batched は 4 ASIN すべてで拾った。速さ (111.3s -> 29.0s/ASIN) は結果であって
# 選定理由ではない。ここで守るのは「まとめること」と「全レビューが入ること」。

def _write_reviews(tmp_path, reviews, asin="B0BATCH001"):
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir(exist_ok=True)
    (raw_dir / f"{asin}.json").write_text(json.dumps({
        "asin": asin, "fetched_at": "2026-09-06T00:00:00Z",
        "api_review": {"rate": 4.6, "count": len(reviews), "url": "https://x/r"},
        "reviews": reviews,
    }, ensure_ascii=False), encoding="utf-8")
    return raw_dir


def test_yahoo_reviews_become_a_single_candidate(tmp_path):
    """10 レビューで gemma を 10 回叩かない。"""
    reviews = [{"rating": 5, "title": f"題{i}", "body": f"本文{i}"} for i in range(10)]
    candidates, _ = gather_yahoo_aggregate("B0BATCH001", raw_dir=_write_reviews(tmp_path, reviews))
    assert len(candidates) == 1


def test_every_review_survives_into_the_candidate(tmp_path):
    """1 件でも落ちると、落ちたのが少数派の不満だったときに効いてしまう。"""
    reviews = [{"rating": 5, "title": "", "body": f"レビュー本文{i}"} for i in range(10)]
    candidates, _ = gather_yahoo_aggregate("B0BATCH001", raw_dir=_write_reviews(tmp_path, reviews))
    text = candidates[0]["text"]
    for i in range(10):
        assert f"レビュー本文{i}" in text


def test_long_reviews_do_not_crowd_out_later_ones(tmp_path):
    """長い賞賛レビューが枠を食って、後ろの不満が切り捨てられないこと。

    これを落とすと「まとめた意味」が消える — 賞賛の長文だけ残る。
    """
    reviews = [{"rating": 5, "title": "", "body": "満足です。" * 900} for _ in range(9)]
    reviews.append({"rating": 2, "title": "", "body": "ここが不満だった"})
    candidates, _ = gather_yahoo_aggregate("B0BATCH001", raw_dir=_write_reviews(tmp_path, reviews))
    assert "ここが不満だった" in candidates[0]["text"]


def test_candidate_respects_max_candidate_text_len(tmp_path):
    reviews = [{"rating": 5, "title": "", "body": "あ" * 2000} for _ in range(10)]
    candidates, _ = gather_yahoo_aggregate("B0BATCH001", raw_dir=_write_reviews(tmp_path, reviews))
    from scripts.mine_experience import MAX_CANDIDATE_TEXT_LEN
    assert len(candidates[0]["text"]) <= MAX_CANDIDATE_TEXT_LEN


def test_max_reviews_still_caps_the_input(tmp_path):
    reviews = [{"rating": 5, "title": "", "body": f"本文{i}"} for i in range(30)]
    candidates, _ = gather_yahoo_aggregate(
        "B0BATCH001", raw_dir=_write_reviews(tmp_path, reviews), max_reviews=10)
    text = candidates[0]["text"]
    assert "本文9" in text
    assert "本文10" not in text


def test_empty_bodies_produce_no_candidate(tmp_path):
    reviews = [{"rating": 5, "title": "", "body": "  "} for _ in range(3)]
    candidates, stats = gather_yahoo_aggregate(
        "B0BATCH001", raw_dir=_write_reviews(tmp_path, reviews))
    assert candidates == []
    # rating_stats は api_review 由来なので残る
    assert stats["count"] == 3


def test_candidate_keeps_aggregate_framing(tmp_path):
    """usable_as=paraphrase の前提。行ごとの帰属を名乗らない。"""
    reviews = [{"rating": 5, "title": "題", "body": "本文"}]
    candidates, _ = gather_yahoo_aggregate("B0BATCH001", raw_dir=_write_reviews(tmp_path, reviews))
    assert candidates[0]["source_type"] == "yahoo_review_aggregate"
    assert candidates[0]["source_url"] == ""


# --------------------------------------------------------------------------
# select_mining_targets: 鮮度を見た対象選定 + K8 volume 上の ledger (#6602)
# --------------------------------------------------------------------------

from datetime import datetime, timedelta, timezone  # noqa: E402

_NOW = datetime(2026, 9, 14, 0, 0, tzinfo=timezone.utc)


def _iso(days_ago: float) -> str:
    return (_NOW - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _pool(tmp_path, asins):
    queue = tmp_path / "queue"
    queue.mkdir(exist_ok=True)
    for i, a in enumerate(asins):
        (queue / f"{i:03d}.json").write_text(json.dumps({"asin": a}), encoding="utf-8")
    # articles_dir は既定で実リポジトリの data/articles を見に行く (#4841) ので、
    # これらのテストが実データを拾わないよう存在しないディレクトリに逸らす。
    return {
        "audit_path": tmp_path / "missing.json", "rewrite_queue_dir": queue,
        "articles_dir": tmp_path / "articles_missing",
    }


def _exp(base, asin, days_ago):
    d = base / asin
    d.mkdir(parents=True, exist_ok=True)
    (d / "experience.json").write_text(json.dumps({"generated_at": _iso(days_ago)}), encoding="utf-8")


def test_mining_selection_skips_fresh_and_fills_limit_from_the_rest(tmp_path):
    """09-07〜13 の再現: 先頭 3 件が毎日掘り直され、後ろが永遠に回ってこない。"""
    base = tmp_path / "per_asin"
    asins = ["B0AAAAAAA1", "B0AAAAAAA2", "B0AAAAAAA3", "B0AAAAAAA4", "B0AAAAAAA5"]
    for a in asins[:3]:
        _exp(base, a, days_ago=1)
    targets, report = mine_experience.select_mining_targets(
        limit=3, base=base, ledger={}, now=_NOW, **_pool(tmp_path, asins))
    assert targets == ["B0AAAAAAA4", "B0AAAAAAA5"]
    assert report["counts"] == {"fresh": 3, "never": 2}


def test_mining_selection_priority_never_then_degraded_then_oldest(tmp_path):
    base = tmp_path / "per_asin"
    asins = ["B0STALENEW", "B0STALEOLD", "B0DEGRADED", "B0NEVER001", "B0NOYIELD1"]
    stale_new, stale_old, degraded, never, noyield = asins
    _exp(base, stale_new, days_ago=35)
    _exp(base, stale_old, days_ago=60)
    _exp(base, degraded, days_ago=10)
    ledger = {
        degraded: {"last_attempt": _iso(10), "written": True, "agy": "failed"},
        noyield: {"last_attempt": _iso(40), "written": False, "agy": "ok"},
    }
    targets, report = mine_experience.select_mining_targets(
        limit=0, base=base, ledger=ledger, now=_NOW, **_pool(tmp_path, asins))
    assert targets == [never, degraded, noyield, stale_old, stale_new]
    assert [s["reason"] for s in report["selected"]] == [
        "never", "agy_degraded", "no_yield_retry", "stale", "stale"]


def test_mining_selection_does_not_retry_recent_no_yield(tmp_path):
    """0 件の ASIN はファイルが書かれない。ledger が無いと毎日先頭に居座る。"""
    asin = "B0NOYIELD1"
    ledger = {asin: {"last_attempt": _iso(3), "written": False, "agy": "ok"}}
    targets, report = mine_experience.select_mining_targets(
        limit=0, base=tmp_path / "per_asin", ledger=ledger, now=_NOW, **_pool(tmp_path, [asin]))
    assert targets == []
    assert report["counts"] == {"no_yield_recent": 1}


def test_mining_selection_agy_degraded_waits_a_week_and_needs_matching_attempt(tmp_path):
    base = tmp_path / "per_asin"
    recent, old_ledger = "B0DEGRADE1", "B0DEGRADE2"
    _exp(base, recent, days_ago=3)
    _exp(base, old_ledger, days_ago=10)
    ledger = {
        recent: {"last_attempt": _iso(3), "written": True, "agy": "breaker"},
        # ledger の最終試行が experience.json より古い = その回の記録ではない
        old_ledger: {"last_attempt": _iso(20), "written": True, "agy": "failed"},
    }
    targets, report = mine_experience.select_mining_targets(
        limit=0, base=base, ledger=ledger, now=_NOW, **_pool(tmp_path, [recent, old_ledger]))
    assert targets == []
    assert report["counts"] == {"fresh": 2}


def test_mining_selection_explicit_asins_bypass_freshness_and_come_first(tmp_path):
    base = tmp_path / "per_asin"
    _exp(base, "B0EXPLICI1", days_ago=1)
    targets, report = mine_experience.select_mining_targets(
        limit=2, asins=["B0EXPLICI1"], base=base, ledger={}, now=_NOW,
        **_pool(tmp_path, ["B0AAAAAAA1", "B0AAAAAAA2"]))
    assert targets == ["B0EXPLICI1", "B0AAAAAAA1"]
    assert report["selected"][0]["reason"] == "explicit"


def test_explicit_agy_degraded_runs_as_retry(tmp_path, monkeypatch):
    """手で指定しても agy 抜きの分は取り直しとして run に渡る (amazon-home-ops#459)。"""
    base = tmp_path / "per_asin"
    _exp(base, "B0DEGRADE1", days_ago=20)
    _exp(base, "B0DEGRADE2", days_ago=2)  # 7 日の待ちの途中
    _exp(base, "B0EXPLICI1", days_ago=20)
    ledger = {
        "B0DEGRADE1": {"last_attempt": _iso(20), "written": True, "agy": "failed"},
        "B0DEGRADE2": {"last_attempt": _iso(2), "written": True, "agy": "failed"},
        "B0EXPLICI1": {"last_attempt": _iso(20), "written": True, "agy": "ok"},
    }
    asins = ["B0DEGRADE1", "B0DEGRADE2", "B0EXPLICI1"]
    _, report = mine_experience.select_mining_targets(
        limit=3, asins=asins, base=base, ledger=ledger, now=_NOW,
        **_pool(tmp_path, []))
    assert report["selected"] == [
        {"asin": "B0DEGRADE1", "reason": "explicit", "retry_as": "agy_degraded"},
        {"asin": "B0DEGRADE2", "reason": "explicit", "retry_as": "agy_degraded"},
        {"asin": "B0EXPLICI1", "reason": "explicit"},
    ]

    seen = {}
    monkeypatch.setattr(mine_experience, "select_mining_targets", lambda **kw: (asins, report))
    monkeypatch.setattr(mine_experience, "run", lambda targets, **kw: seen.update(kw["reasons"]))
    monkeypatch.setattr(sys, "argv", ["mine_experience", "--base", str(base), "--ledger", str(tmp_path / "l.json")])
    assert mine_experience.main() == 0
    assert seen == {"B0DEGRADE1": "agy_degraded", "B0DEGRADE2": "agy_degraded", "B0EXPLICI1": "explicit"}


def test_mining_selection_warns_on_explicit_asins_it_drops(tmp_path, caplog):
    # B0 形式でない明示指定 (書籍の ISBN 型 ASIN 等) は対象外だが、黙って落とさず
    # 警告に出す。落とした枠は従来どおり自動選定で埋まる。
    base = tmp_path / "per_asin"
    with caplog.at_level("WARNING"):
        targets, _ = mine_experience.select_mining_targets(
            limit=2, asins=["4861487315", "B0EXPLICI1"], base=base, ledger={}, now=_NOW,
            **_pool(tmp_path, ["B0AAAAAAA1"]))
    assert targets == ["B0EXPLICI1", "B0AAAAAAA1"]
    warned = [r.getMessage() for r in caplog.records if "4861487315" in r.getMessage()]
    assert len(warned) == 1 and "B0EXPLICI1" not in warned[0]


def test_mining_selection_does_not_warn_when_all_explicit_asins_are_valid(tmp_path, caplog):
    base = tmp_path / "per_asin"
    with caplog.at_level("WARNING"):
        mine_experience.select_mining_targets(
            limit=1, asins=["B0EXPLICI1"], base=base, ledger={}, now=_NOW,
            **_pool(tmp_path, []))
    assert not any("--asins" in r.getMessage() for r in caplog.records)


def test_ledger_missing_or_broken_starts_empty(tmp_path):
    assert mine_experience.load_ledger(tmp_path / "none.json") == {}
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    assert mine_experience.load_ledger(broken) == {}


def test_ledger_round_trip(tmp_path):
    path = tmp_path / "vol" / "mining_ledger.json"
    mine_experience.save_ledger(path, {"B0AAAAAAA1": {"written": True}})
    assert mine_experience.load_ledger(path) == {"B0AAAAAAA1": {"written": True}}
    assert not path.with_suffix(".json.tmp").exists()


def test_default_ledger_lives_next_to_raw_dir(monkeypatch, tmp_path):
    monkeypatch.delenv("EXPERIENCE_LEDGER", raising=False)
    monkeypatch.setenv("EXPERIENCE_RAW_DIR", str(tmp_path))
    assert mine_experience.default_ledger_path() == tmp_path / "mining_ledger.json"


def test_run_records_every_attempt_in_ledger_and_job_summary(tmp_path, monkeypatch):
    """0 件の回も ledger に残す。Job Summary には ASIN ごとに 1 行ずつ追記する。"""
    import scripts.mine_experience as mod
    payload = {"asin": "x", "generated_at": "now", "model": "m", "rating_stats": {},
               "snippets": [{"aspect": "不満", "text": "t"}]}

    def fake_gather_antigravity(product_name, brand, **kw):
        kw["breaker"].record_ok()
        return [{"text": "素材", "source_type": "antigravity"}]

    def fake_mine_asin(asin, **kw):
        kw["agy_fallback"]()  # 他のソースは 0 件だった
        return payload if asin == "B0WRITTEN1" else None

    monkeypatch.setattr(mod, "resolve_product_identity", lambda asin, base=None: ("t", "p", "b"))
    monkeypatch.setattr(mod, "gather_antigravity", fake_gather_antigravity)
    monkeypatch.setattr(mod, "mine_asin", fake_mine_asin)
    summary_file = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_file))
    ledger_path = tmp_path / "vol" / "mining_ledger.json"

    mod.run(["B0WRITTEN1", "B0NOYIELD1"], base=tmp_path / "per_asin", ledger_path=ledger_path,
            ledger={}, reasons={"B0WRITTEN1": "never", "B0NOYIELD1": "stale"})

    saved = mod.load_ledger(ledger_path)
    assert saved["B0WRITTEN1"]["written"] is True
    assert saved["B0WRITTEN1"]["snippets"] == 1
    assert saved["B0WRITTEN1"]["agy"] == "ok"
    assert saved["B0NOYIELD1"]["written"] is False
    text = summary_file.read_text(encoding="utf-8")
    assert "| B0WRITTEN1 | 未処理 | 書けた | 1 | ok |" in text
    assert "| B0NOYIELD1 | 期限切れ | 0 件 | 0 | ok |" in text
    assert "**完了**" in text


def test_run_saves_ledger_after_each_asin(tmp_path, monkeypatch):
    """step timeout で打ち切られても、そこまでの試行が残る。"""
    import scripts.mine_experience as mod
    ledger_path = tmp_path / "mining_ledger.json"
    seen = []

    def fake_mine_asin(asin, **kw):
        seen.append(set(mod.load_ledger(ledger_path)))
        return None

    monkeypatch.setattr(mod, "mine_asin", fake_mine_asin)
    mod.run(["B0AAAAAAA1", "B0AAAAAAA2"], base=tmp_path, ledger_path=ledger_path, ledger={})
    assert seen == [set(), {"B0AAAAAAA1"}]


def test_report_selection_writes_coverage_to_job_summary(tmp_path, monkeypatch):
    summary_file = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_file))
    mine_experience.report_selection({
        "candidates": 80, "ledger_entries": 5,
        "counts": {"fresh": 19, "never": 61},
        "selected": [{"asin": "B0AAAAAAA1", "reason": "never"}],
    })
    text = summary_file.read_text(encoding="utf-8")
    assert "候補 **80** 件" in text and "**19** 件 (24%)" in text
    assert "| 未処理 | 61 |" in text
    assert "今回掘る: **1** 件 (未処理 1)" in text


def test_report_selection_shows_backlog_eta_when_present(tmp_path, monkeypatch):
    """#6602: 未処理を回り切るのに何 run かかるかを Job Summary で見えるようにする。"""
    summary_file = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_file))
    mine_experience.report_selection({
        "candidates": 2437, "ledger_entries": 125,
        "counts": {"fresh": 11, "never": 2404, "no_yield_recent": 21, "stale": 1},
        "selected": [{"asin": "B0AAAAAAA1", "reason": "never"}] * 20,
        "limit": 20, "backlog_remaining": 2406,
    })
    text = summary_file.read_text(encoding="utf-8")
    assert "残り **2406** 件" in text
    assert "最短 **121 run**" in text  # ceil(2406 / 20)


def test_report_selection_omits_eta_when_backlog_field_absent(tmp_path, monkeypatch):
    """limit/backlog_remaining を渡さない旧呼び出しでも壊れない。"""
    summary_file = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_file))
    mine_experience.report_selection({
        "candidates": 80, "ledger_entries": 5,
        "counts": {"fresh": 19, "never": 61},
        "selected": [{"asin": "B0AAAAAAA1", "reason": "never"}],
    })
    text = summary_file.read_text(encoding="utf-8")
    assert "最短" not in text


def test_select_mining_targets_reports_limit_and_backlog_remaining(tmp_path):
    base = tmp_path / "per_asin"
    asins = [f"B0AAAAAA{i:02d}" for i in range(5)]
    targets, report = mine_experience.select_mining_targets(
        limit=2, base=base, ledger={}, now=_NOW, **_pool(tmp_path, asins))
    assert len(targets) == 2
    assert report["limit"] == 2
    assert report["backlog_remaining"] == 3  # 5 件が未処理・うち2件だけ今回選ばれた


def test_backlog_remaining_excludes_explicit_asins(tmp_path):
    """--asins は eligible の外から来る。残数を負にしたり過小に出したりしない。"""
    base = tmp_path / "per_asin"
    asins = [f"B0AAAAAA{i:02d}" for i in range(5)]
    pool = _pool(tmp_path, asins)
    _, report = mine_experience.select_mining_targets(
        limit=20, asins=["B0ZZZZZZ99"], base=base, ledger={}, now=_NOW, **pool)
    assert report["backlog_remaining"] == 0  # 5 件すべて採用済み。-1 にしない

    _, report = mine_experience.select_mining_targets(
        limit=3, asins=["B0ZZZZZZ99"], base=base, ledger={}, now=_NOW, **pool)
    assert report["backlog_remaining"] == 3  # 3 枠のうち 1 枠は explicit、掘れたのは 2 件


def test_crawl_uses_the_same_selection_as_mining():
    """原文を取る ASIN と掘る ASIN がずれると、掘る側で Yahoo 候補が 0 件になる。"""
    src = pathlib.Path("scripts/crawl_yahoo_reviews.py").read_text(encoding="utf-8")
    assert "select_mining_targets(" in src
    assert "select_targets(limit" not in src


# --- run 単位の「応答しないホスト」skip (#6602) ---------------------------------

def _fake_http_send(timeout_hosts: set[str], calls: list[str]):
    def send(self, request, *args, **kwargs):
        calls.append(request.url)
        host = requests.utils.urlparse(request.url).hostname
        if host in timeout_hosts:
            raise requests.ReadTimeout("read timed out", request=request)
        resp = requests.Response()
        resp.status_code = 200
        resp.url = request.url
        resp._content = b"<html><body>ok</body></html>"
        resp.request = request
        return resp
    return send


def test_dead_host_is_skipped_for_rest_of_run_after_one_timeout(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send",
                        _fake_http_send({"www.biccamera.com"}, calls))
    session, adapter = mine_experience.make_session("http://localhost:11434")

    for _ in range(3):
        with pytest.raises(requests.RequestException):
            session.get("https://www.biccamera.com/bc/item/1/", timeout=20)
    assert session.get("https://example.com/", timeout=20).status_code == 200

    # timeout を払うのは最初の 1 回だけ。2 回目以降は送らない
    assert calls == ["https://www.biccamera.com/bc/item/1/", "https://example.com/"]
    assert adapter.summary() == {"hosts": ["www.biccamera.com"], "skipped_requests": 2}


def test_dead_host_skip_is_a_request_exception_so_callers_just_drop_the_url(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send",
                        _fake_http_send({"www.yodobashi.com"}, calls))
    session, _ = mine_experience.make_session()
    text = "口コミ https://www.yodobashi.com/a https://www.yodobashi.com/b https://example.com/c"

    assert mine_experience.resolve_source_urls(text, session=session) == ["https://example.com/c"]
    assert calls == ["https://www.yodobashi.com/a", "https://example.com/c"]


def test_ollama_host_is_never_marked_dead(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send",
                        _fake_http_send({"k8-ollama"}, calls))
    session, adapter = mine_experience.make_session("http://k8-ollama:11434")

    for _ in range(2):
        with pytest.raises(requests.ReadTimeout):
            session.post("http://k8-ollama:11434/api/generate", json={}, timeout=180)
    # 1 回の遅い応答で gemma を止めると、その run の抽出が全部死ぬ
    assert len(calls) == 2
    assert adapter.summary() == {"hosts": [], "skipped_requests": 0}


def test_non_timeout_errors_do_not_mark_host_dead(monkeypatch):
    def send(self, request, *args, **kwargs):
        raise requests.ConnectionError("Name or service not known", request=request)
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    session, adapter = mine_experience.make_session()

    for _ in range(2):
        with pytest.raises(requests.ConnectionError):
            session.get("https://hoobby.net/x", timeout=20)
    assert adapter.summary() == {"hosts": [], "skipped_requests": 0}


def test_run_reports_dead_hosts_in_summary(tmp_path, monkeypatch):
    monkeypatch.setattr(mine_experience, "mine_asin", lambda *a, **k: None)
    summary = run(["B000000001"], base=tmp_path)
    assert summary["dead_hosts"] == {"hosts": [], "skipped_requests": 0}


def test_dead_host_applies_to_redirect_target_of_grounding_url(monkeypatch):
    """09-14 の timeout 18 件のうち 11 件は grounding redirect を辿った先だった。"""
    calls: list[str] = []
    inner = _fake_http_send({"www.biccamera.com"}, calls)

    def send(self, request, *args, **kwargs):
        if "vertexaisearch" in request.url:
            calls.append(request.url)
            resp = requests.Response()
            resp.status_code = 302
            resp.headers["Location"] = "https://www.biccamera.com/bc/item/9/"
            resp.url = request.url
            resp._content = b""
            resp.request = request
            return resp
        return inner(self, request, *args, **kwargs)
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    session, adapter = mine_experience.make_session()
    g = "https://vertexaisearch.cloud.google.com/grounding-api-redirect/"
    text = f"{g}AAA {g}BBB"

    assert mine_experience.resolve_source_urls(text, session=session) == []
    assert calls == [f"{g}AAA", "https://www.biccamera.com/bc/item/9/", f"{g}BBB"]
    assert adapter.summary() == {"hosts": ["www.biccamera.com"], "skipped_requests": 1}


# --------------------------------------------------------------------------
# TimingTracker (#6602 P2: gemma / agy / http / other の内訳計測、観測のみ)
# --------------------------------------------------------------------------

def test_timing_tracker_summary_defaults_to_zero_without_duration_fields():
    """response フィールドはあっても prompt_eval_duration 等が無ければ 0 のまま
    (旧バージョン等で欠けていても壊れない)。"""
    t = TimingTracker()
    t.record_gemma_response({"response": "{}"})
    s = t.summary()
    assert s["gemma_calls"] == 1
    assert s["gemma_prompt_eval_seconds"] == 0.0
    assert s["gemma_eval_seconds"] == 0.0
    assert s["gemma_prompt_eval_count"] == 0
    assert s["gemma_eval_count"] == 0


def test_timing_tracker_record_gemma_response_ignores_non_dict_payload():
    t = TimingTracker()
    t.record_gemma_response("not a dict")
    assert t.gemma_calls == 0


def test_timing_tracker_add_accumulates_per_bucket():
    t = TimingTracker()
    t.add("gemma", 1.0)
    t.add("gemma", 0.5)
    t.add("agy", 2.0)
    assert t.summary()["seconds"] == {"agy": 2.0, "gemma": 1.5, "http": 0.0, "other": 0.0}


def test_extract_snippets_records_gemma_response_stats_when_timing_given():
    """prompt_eval_duration/eval_duration (ns) と count を timing に積算する。"""
    inner = json.dumps({"entailed": True, "snippets": []})
    resp_json = {
        "response": inner,
        "prompt_eval_duration": 1_500_000_000,
        "eval_duration": 500_000_000,
        "prompt_eval_count": 300,
        "eval_count": 20,
    }
    session = _FakeSession([_FakeResponse(resp_json)])
    candidate = {"text": "本文", "source_type": "blog", "source_url": ""}
    timing = TimingTracker()
    extract_snippets(candidate, "商品名", "ブランド", "http://ollama", "gemma4",
                      session, sleeper=lambda s: None, timing=timing)
    s = timing.summary()
    assert s["gemma_calls"] == 1
    assert s["gemma_prompt_eval_seconds"] == pytest.approx(1.5)
    assert s["gemma_eval_seconds"] == pytest.approx(0.5)
    assert s["gemma_prompt_eval_count"] == 300
    assert s["gemma_eval_count"] == 20
    assert s["seconds"]["gemma"] >= 0.0


def test_extract_snippets_without_timing_is_unchanged():
    """timing 未指定 (既定 None) でも従来どおり動く。"""
    inner = json.dumps({"entailed": True, "snippets": []})
    session = _FakeSession([_FakeResponse({"response": inner})])
    candidate = {"text": "本文", "source_type": "blog", "source_url": ""}
    result = extract_snippets(candidate, "商品名", "ブランド", "http://ollama", "gemma4",
                               session, sleeper=lambda s: None)
    assert result == []


def test_gather_antigravity_records_agy_and_http_timing(monkeypatch):
    """agy subprocess 実行は agy バケット、出典 URL 解決は http バケットに分かれる。"""
    live = "https://a.example.jp/1"
    out = f"* 連動が好評です。 出典: {live}"
    monkeypatch.setattr(
        "scripts.mine_experience.subprocess.run",
        lambda cmd, **kw: _FakeCompletedProcess(returncode=0, stdout=out))
    timing = TimingTracker()
    result = gather_antigravity(
        "商品名", "ブランド", session=_UrlSession({live: (200, live)}), timing=timing)
    assert len(result) == 1
    s = timing.summary()["seconds"]
    assert s["agy"] >= 0.0
    assert s["http"] >= 0.0
    assert s["gemma"] == 0.0


def test_run_includes_timing_breakdown_in_summary_and_job_summary(tmp_path, monkeypatch):
    """run() は timing を集計し、summary['timing'] と Job Summary の両方に出す。"""
    import time as time_mod
    import scripts.mine_experience as mod

    def fake_mine_asin(asin, **kw):
        timing = kw["timing"]
        timing.add("gemma", 0.01)
        timing.record_gemma_response({
            "prompt_eval_duration": 2_000_000_000,
            "eval_duration": 1_000_000_000,
            "prompt_eval_count": 500,
            "eval_count": 50,
        })
        time_mod.sleep(0.001)  # summary['timing']['seconds']['other'] を 0 超にする
        return None

    monkeypatch.setattr(mod, "mine_asin", fake_mine_asin)
    summary_file = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_file))

    summary = mod.run(["B0TIMING01"], base=tmp_path / "per_asin", ledger={})

    t = summary["timing"]
    assert t["gemma_calls"] == 1
    assert t["gemma_prompt_eval_seconds"] == pytest.approx(2.0)
    assert t["gemma_eval_seconds"] == pytest.approx(1.0)
    assert t["gemma_prompt_eval_count"] == 500
    assert t["gemma_eval_count"] == 50
    assert t["seconds"]["gemma"] >= 0.01
    assert t["seconds"]["other"] >= 0.0

    text = summary_file.read_text(encoding="utf-8")
    assert "所要時間の内訳" in text
    assert "gemma 呼び出し 1 回" in text


def test_run_timing_is_all_zero_in_dry_run(tmp_path, monkeypatch):
    monkeypatch.setattr(mine_experience, "mine_asin", lambda *a, **k: None)
    summary = run(["B0DRYRUN01"], base=tmp_path, dry_run=True)
    assert summary["timing"]["seconds"] == {"agy": 0.0, "gemma": 0.0, "http": 0.0, "other": 0.0}
    assert summary["timing"]["gemma_calls"] == 0


# --------------------------------------------------------------------------
# agy は他のソースで 0 件の ASIN だけ (amazon-home-ops#459)
# --------------------------------------------------------------------------

def _run_fallback(tmp_path, monkeypatch, *, blog, agy_ok=True, old_count=0, reason="never", prev=None):
    """blog から blog 件抽出できる 1 ASIN を本物の mine_asin で回す。
    (agy を呼んだ回数, summary, ledger entry, 残った snippet の text) を返す。"""
    asin = "B0FALLBK01"
    base = tmp_path / "per_asin"
    exp = base / asin / "experience.json"
    if old_count:
        exp.parent.mkdir(parents=True)
        exp.write_text(json.dumps({"asin": asin, "generated_at": _iso(40),
                                   "snippets": [{"text": "old"}] * old_count}), encoding="utf-8")
    calls = []

    def fake_agy(product_name, brand, **kw):
        calls.append(product_name)
        if not agy_ok:
            kw["breaker"].record_error("RESOURCE_EXHAUSTED")
            return []
        kw["breaker"].record_ok()
        return [{"text": "agy", "source_type": "antigravity", "source_url": ""}]

    mod = mine_experience
    monkeypatch.setattr(mod, "resolve_product_identity", lambda a, base=None: ("t", "p", "b"))
    monkeypatch.setattr(mod, "gather_antigravity", fake_agy)
    # 候補の本文はあるのに gemma が商品違いと判定した (抽出 0 件) 場合も「0 件」に数える
    monkeypatch.setattr(mod, "gather_third_party", lambda *a, **k: [{"text": "blog", "source_type": "blog"}])
    monkeypatch.setattr(mod, "gather_threads", lambda *a, **k: [])
    monkeypatch.setattr(mod, "gather_youtube_opportunistic", lambda *a, **k: [])
    monkeypatch.setattr(mod, "gather_yahoo_aggregate", lambda a: ([], {}))
    monkeypatch.setattr(mod, "extract_snippets", lambda c, *a, **k: [{"text": c["text"]}] * (
        blog if c["text"] == "blog" else 2))
    ledger = {asin: prev} if prev else {}
    summary = mod.run([asin], base=base, ledger=ledger, reasons={asin: reason})
    left = [x["text"] for x in json.loads(exp.read_text(encoding="utf-8"))["snippets"]] if exp.exists() else None
    return len(calls), summary, ledger[asin], left


def test_agy_is_not_called_when_other_sources_yield(tmp_path, monkeypatch):
    calls, summary, entry, left = _run_fallback(tmp_path, monkeypatch, blog=1)
    assert calls == 0
    assert left == ["blog"]
    assert entry["agy"] == "not_needed" and entry["written"] is True
    assert (summary["agy_not_needed"], summary["agy"]["ok"]) == (1, 0)


def test_agy_is_called_once_when_other_sources_yield_nothing(tmp_path, monkeypatch):
    calls, summary, entry, left = _run_fallback(tmp_path, monkeypatch, blog=0)
    assert calls == 1
    assert left == ["agy"] * 2
    assert entry["agy"] == "ok" and entry["written"] is True
    assert summary["agy_not_needed"] == 0


def test_agy_down_fallback_is_still_recorded_as_down(tmp_path, monkeypatch):
    """要るのに止まっていた回は、これまでどおり 7 日後の取り直しに回る。"""
    calls, _, entry, left = _run_fallback(tmp_path, monkeypatch, blog=0, agy_ok=False)
    assert calls == 1 and left is None
    assert entry["agy"] == "errored" and entry["written"] is False
    assert mine_experience._agy_down(entry)


def test_stale_remine_without_agy_does_not_shrink_material(tmp_path, monkeypatch):
    """前は agy の素材も入っていた分を、他のソースだけの少ない素材で上書きしない。"""
    calls, summary, entry, left = _run_fallback(tmp_path, monkeypatch, blog=1, old_count=3, reason="stale")
    assert calls == 0
    assert left == ["old"] * 3
    assert entry["kept"] is True and "degraded" not in entry
    assert (summary["written"], summary["kept"], summary["skipped"]) == (0, 1, 0)


def test_stale_remine_with_no_yield_is_not_retried_every_run(tmp_path, monkeypatch):
    """agy まで呼んで 0 件だった期限切れは、確かめ直した日から 30 日待つ。"""
    base = tmp_path / "per_asin"
    monkeypatch.setattr(mine_experience, "_call_agy", lambda a, **kw: ([], "ok"))
    monkeypatch.setattr(mine_experience, "mine_asin", lambda a, **kw: kw["agy_fallback"]() or None)
    monkeypatch.setattr(mine_experience, "_now_iso", lambda: _iso(0))
    asin = "B0STALE001"
    (base / asin).mkdir(parents=True)
    (base / asin / "experience.json").write_text(
        json.dumps({"generated_at": _iso(40), "snippets": [{"text": "old"}]}), encoding="utf-8")
    ledger = {}
    mine_experience.run([asin], base=base, ledger=ledger, reasons={asin: "stale"})
    assert ledger[asin]["kept"] is True
    assert mine_experience.classify_target(asin, base=base, ledger=ledger, now=_NOW)[0] == "fresh"


def test_stale_remine_without_agy_overwrites_when_material_does_not_shrink(tmp_path, monkeypatch):
    calls, _, entry, left = _run_fallback(tmp_path, monkeypatch, blog=3, old_count=3, reason="stale")
    assert calls == 0 and left == ["blog"] * 3
    assert entry["written"] is True


def test_degraded_retry_calls_agy_even_if_other_sources_yield(tmp_path, monkeypatch):
    """agy 抜きで書いた分の取り直しは素材を増やすのが目的なので、先に agy を呼ぶ。"""
    calls, _, entry, left = _run_fallback(
        tmp_path, monkeypatch, blog=1, old_count=1, reason="agy_degraded",
        prev={"last_attempt": _iso(10), "written": True, "agy": "breaker"})
    assert calls == 1 and left == ["agy", "agy", "blog"]
    assert entry["agy"] == "ok"


def test_not_needed_is_not_selected_as_an_agy_retry(tmp_path):
    asin = "B0NOTNEED1"
    exp = tmp_path / asin / "experience.json"
    exp.parent.mkdir(parents=True)
    exp.write_text(json.dumps({"generated_at": _iso(10), "snippets": [{"text": "x"}]}), encoding="utf-8")
    ledger = {asin: {"last_attempt": _iso(10), "written": True, "agy": "not_needed"}}
    reason, _ = mine_experience.classify_target(
        asin, base=tmp_path, ledger=ledger, now=_NOW)
    assert reason == "fresh"


def test_run_skips_agy_for_unknown_asin_and_records_unavailable(tmp_path, monkeypatch):
    import scripts.mine_experience as mod
    called = []
    monkeypatch.setattr(mod, "resolve_product_identity", lambda asin, base=None: ("", "", ""))
    monkeypatch.setattr(mod, "gather_antigravity", lambda *a, **k: called.append(a) or [])
    monkeypatch.setattr(mod, "mine_asin", lambda asin, **kw: None)
    ledger = {}
    mod.run(["B0UNKNOWN1"], base=tmp_path, ledger=ledger)
    assert called == []
    assert ledger["B0UNKNOWN1"]["agy"] == "unavailable"


def test_mine_asin_uses_prefetched_agy_candidates_without_calling_agy(monkeypatch):
    import scripts.mine_experience as mod
    monkeypatch.setattr(mod, "resolve_product_identity", lambda asin, base=None: ("t", "p", "b"))
    monkeypatch.setattr(mod, "gather_antigravity", lambda *a, **k: pytest.fail("agy を呼んではいけない"))
    for name in ("gather_third_party", "gather_threads", "gather_youtube_opportunistic"):
        monkeypatch.setattr(mod, name, lambda *a, **k: [])
    monkeypatch.setattr(mod, "gather_yahoo_aggregate", lambda asin: ([], {}))
    seen = []
    monkeypatch.setattr(mod, "extract_snippets", lambda c, *a, **k: seen.append(c["text"]) or [])
    mod.mine_asin("B0PREFETCH", agy_candidates=[{"text": "先読み済み", "source_type": "antigravity"}])
    assert seen == ["先読み済み"]


def test_run_timing_includes_fallback_agy(tmp_path, monkeypatch):
    import scripts.mine_experience as mod

    def fake_gather_antigravity(product_name, brand, **kw):
        kw["timing"].add("agy", 2.0)
        kw["timing"].add("http", 0.5)
        return []

    monkeypatch.setattr(mod, "resolve_product_identity", lambda a, base=None: ("t", a, "b"))
    monkeypatch.setattr(mod, "gather_antigravity", fake_gather_antigravity)
    monkeypatch.setattr(mod, "mine_asin", lambda asin, **kw: kw["agy_fallback"]() or None)
    t = mod.run(["B0WALL0001", "B0WALL0002"], base=tmp_path, ledger={})["timing"]
    assert t["seconds"]["agy"] == pytest.approx(4.0)
    assert t["seconds"]["http"] == pytest.approx(1.0)
    assert t["seconds"]["other"] >= 0.0


def test_gather_youtube_opportunistic_skips_title_only_items(tmp_path, monkeypatch):
    # #8162 案 A: title_only タグの付いた項目は字幕取得の対象にしない
    # (未確認の同定を体験談の引用候補にしない)。
    asin = "B0TITLEONLY"
    (tmp_path / asin).mkdir(parents=True)
    (tmp_path / asin / "youtube.json").write_text(json.dumps({"items": [
        {"title": "一般語の別商品", "url": "https://www.youtube.com/watch?v=titleonly01",
         "_match": "title_only"},
        {"title": "判定済みの動画", "url": "https://www.youtube.com/watch?v=confirmed01"},
    ]}), encoding="utf-8")

    fetched = []

    import youtube_transcript_api

    class _FakeTranscriptApi:
        def fetch(self, video_id, languages=("en",)):
            fetched.append(video_id)
            # 実物の fetch() と同じく list ではなく FetchedTranscript を返す
            return youtube_transcript_api.FetchedTranscript(
                snippets=[youtube_transcript_api.FetchedTranscriptSnippet(
                    text="体験談テキスト", start=0.0, duration=1.0)],
                video_id=video_id, language="Japanese", language_code="ja",
                is_generated=False)

    monkeypatch.setattr(youtube_transcript_api, "YouTubeTranscriptApi", _FakeTranscriptApi)

    out = gather_youtube_opportunistic(asin, base=tmp_path)
    assert fetched == ["confirmed01"]
    assert [c["source_url"] for c in out] == ["https://www.youtube.com/watch?v=confirmed01"]


def _write_youtube_json(tmp_path, asin, video_ids):
    (tmp_path / asin).mkdir(parents=True)
    (tmp_path / asin / "youtube.json").write_text(json.dumps({"items": [
        {"title": f"動画{v}", "url": f"https://www.youtube.com/watch?v={v}"} for v in video_ids
    ]}), encoding="utf-8")


def test_youtube_transcript_api_installed_version_has_instance_fetch():
    # amazon-home-ops#190: 旧コードは staticmethod の get_transcript を呼んでいたが、
    # 1.2.0 で削除済み。偽物で差し替えるテストだけだと実ライブラリとの食い違いを
    # 拾えないので、requirements.txt で入る実物の形をここで固定する (通信はしない)。
    import inspect

    from youtube_transcript_api import YouTubeTranscriptApi

    fetch = YouTubeTranscriptApi().fetch
    assert "languages" in inspect.signature(fetch).parameters


def test_gather_youtube_opportunistic_joins_real_fetched_transcript(tmp_path, monkeypatch):
    # fetch() が返す実物の FetchedTranscript (dict ではなく .text 属性の snippet 列) から
    # 本文を組み立てられること。旧コードは seg.get("text") で dict を前提にしていた。
    import youtube_transcript_api as yta

    asin = "B0REALFETCH"
    _write_youtube_json(tmp_path, asin, ["realfetch01"])
    calls = []

    def _fake_fetch(self, video_id, languages=("en",)):
        calls.append((video_id, list(languages)))
        return yta.FetchedTranscript(
            snippets=[yta.FetchedTranscriptSnippet(text=t, start=0.0, duration=1.0)
                      for t in ("組み立てが", "簡単でした")],
            video_id=video_id, language="Japanese", language_code="ja", is_generated=False)

    monkeypatch.setattr(yta.YouTubeTranscriptApi, "fetch", _fake_fetch)

    out = gather_youtube_opportunistic(asin, base=tmp_path)
    assert calls == [("realfetch01", ["ja"])]  # 英語字幕は候補にしない
    assert [c["text"] for c in out] == ["組み立てが 簡単でした"]
    assert out[0]["source_type"] == "youtube"


def test_gather_youtube_opportunistic_logs_only_error_type_when_no_ja(tmp_path, monkeypatch, caplog):
    # 日本語字幕が無い動画は skip。例外本文 (言語一覧で数十行) はログに出さず種類名だけ。
    import youtube_transcript_api as yta

    asin = "B0NOJA0001"
    _write_youtube_json(tmp_path, asin, ["noja0000001"])

    class NoTranscriptFound(Exception):
        pass

    def _fake_fetch(self, video_id, languages=("en",)):
        raise NoTranscriptFound("長い本文\n - en (\"English\")\n - ko (\"Korean\")")

    monkeypatch.setattr(yta.YouTubeTranscriptApi, "fetch", _fake_fetch)
    with caplog.at_level("WARNING"):
        assert gather_youtube_opportunistic(asin, base=tmp_path) == []
    msgs = [r.getMessage() for r in caplog.records if "noja0000001" in r.getMessage()]
    assert len(msgs) == 1
    assert "NoTranscriptFound" in msgs[0] and "\n" not in msgs[0]


def test_gather_youtube_opportunistic_skips_once_when_api_shape_mismatches(tmp_path, monkeypatch, caplog):
    # fetch を持たない (旧 0.x 形の) API なら、動画ごとに「字幕無し」へ吸わせず
    # 1 回の警告で抜ける。
    import youtube_transcript_api

    asin = "B0OLDAPI"
    _write_youtube_json(tmp_path, asin, ["oldapi01", "oldapi02"])

    class _OldApi:
        @staticmethod
        def get_transcript(video_id, languages=None):
            pytest.fail("旧 API を呼んではいけない")

    monkeypatch.setattr(youtube_transcript_api, "YouTubeTranscriptApi", _OldApi)
    with caplog.at_level("WARNING"):
        assert gather_youtube_opportunistic(asin, base=tmp_path) == []
    msgs = [r.getMessage() for r in caplog.records]
    assert sum("API が想定と違う" in m for m in msgs) == 1
    assert not any("transcript unavailable" in m for m in msgs)


def test_gather_youtube_opportunistic_returns_empty_when_all_items_are_title_only(tmp_path, monkeypatch):
    asin = "B0ALLTITLEONLY"
    (tmp_path / asin).mkdir(parents=True)
    (tmp_path / asin / "youtube.json").write_text(json.dumps({"items": [
        {"title": "一般語の別商品", "url": "https://www.youtube.com/watch?v=titleonly01",
         "_match": "title_only"},
    ]}), encoding="utf-8")
    # 字幕 API を一切呼ばずに空リストで返る (呼ばれたら pytest.fail)。
    import youtube_transcript_api
    monkeypatch.setattr(
        youtube_transcript_api, "YouTubeTranscriptApi",
        type("X", (), {"fetch": (
            lambda *a, **k: pytest.fail("title_only しか無いのに呼んではいけない"))}))
    assert gather_youtube_opportunistic(asin, base=tmp_path) == []


def test_select_targets_puts_writer_material_requests_first(tmp_path, monkeypatch):
    """#4841 B: 記事レーンが素材待ちで見送った商品 (記事はまだ無い) を先に掘る。"""
    monkeypatch.chdir(tmp_path)
    base = tmp_path / "per_asin"
    articles = tmp_path / "articles"
    _write_article(articles, "B0ARTICLE1", date_prefix="2026-09-15")
    status = tmp_path / "source_status.json"
    status.write_text(json.dumps({
        "B0WAITLATE": {"state": "writable", "material_requested": "2026-09-15",
                       "material_wait_until": "2026-09-17"},
        "B0WAITSOON": {"state": "writable", "material_requested": "2026-09-14",
                       "material_wait_until": "2026-09-16"},
        "B0WRITTEN1": {"state": "written", "material_requested": "2026-09-14"},
        "B0HASEXPER": {"state": "writable", "material_requested": "2026-09-14",
                       "material_wait_until": "2026-09-16"},
        "B0NOREQUES": {"state": "writable"},
    }), encoding="utf-8")
    _write_experience_generated(base, "B0HASEXPER", 1)
    targets = select_targets(
        limit=0, audit_path=tmp_path / "missing.json", rewrite_queue_dir=tmp_path / "missing_dir",
        base=base, articles_dir=articles, now=_COVERAGE_NOW,
        gsc_by_page_path=tmp_path / "missing_gsc.jsonl", source_status_path=status,
    )
    assert targets[:3] == ["B0WAITSOON", "B0WAITLATE", "B0ARTICLE1"]
    assert "B0WRITTEN1" not in targets and "B0NOREQUES" not in targets and "B0HASEXPER" not in targets


def test_select_mining_targets_reports_writer_waiting(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    status = tmp_path / "source_status.json"
    status.write_text(json.dumps({"B0WAITSOON": {"state": "writable", "material_requested": "2026-09-14",
                                                 "material_wait_until": "2026-09-16"}}), encoding="utf-8")
    from scripts.mine_experience import select_mining_targets
    targets, report = select_mining_targets(
        limit=5, base=tmp_path / "per_asin", ledger={}, now=_COVERAGE_NOW,
        audit_path=tmp_path / "missing.json", rewrite_queue_dir=tmp_path / "missing_dir",
        articles_dir=tmp_path / "articles", gsc_by_page_path=tmp_path / "missing_gsc.jsonl",
        source_status_path=status,
    )
    assert targets == ["B0WAITSOON"] and report["writer_waiting_selected"] == 1


# --------------------------------------------------------------------------
# agy が止まっていた回の取り戻し (amazon-home-ops#459)
# --------------------------------------------------------------------------

def _select(tmp_path, ledger, asins=(), **kw):
    kw.setdefault("limit", 0)
    return mine_experience.select_mining_targets(
        base=tmp_path / "per_asin", ledger=ledger, now=_NOW,
        gsc_by_page_path=kw.pop("gsc", tmp_path / "no_gsc.jsonl"),
        **_pool(tmp_path, list(asins)), **kw)


@pytest.mark.parametrize("agy", ["breaker", "errored", "failed", "unavailable"])
def test_no_yield_with_agy_down_is_retried_after_a_week_not_a_month(tmp_path, agy):
    waiting, ready = "B0NOYIELD1", "B0NOYIELD2"
    ledger = {
        waiting: {"last_attempt": _iso(6), "written": False, "agy": agy},
        ready: {"last_attempt": _iso(7), "written": False, "agy": agy},
    }
    targets, report = _select(tmp_path, ledger, [waiting, ready])
    assert targets == [ready]
    assert report["counts"] == {"agy_retry_wait": 1, "agy_no_yield": 1}


def test_agy_degraded_outside_audit_and_queue_is_selected_from_ledger(tmp_path):
    """29 run で 0 回だった抜け: experience.json がある ASIN は母集団に居なかった。"""
    base = tmp_path / "per_asin"
    degraded, healthy, old = "B0DEGRADE1", "B0HEALTHY1", "B0DEGRADE2"
    _exp(base, degraded, days_ago=10)
    _exp(base, healthy, days_ago=40)
    _exp(base, old, days_ago=45)  # 30 日を超えても取り直しのまま
    ledger = {
        degraded: {"last_attempt": _iso(10), "written": True, "agy": "breaker"},
        healthy: {"last_attempt": _iso(40), "written": True, "agy": "ok"},
        old: {"last_attempt": _iso(45), "written": True, "agy": "errored"},
    }
    targets, report = _select(tmp_path, ledger)
    assert sorted(targets) == [degraded, old]
    assert report["counts"] == {"agy_degraded": 2}


def test_agy_retry_is_capped_and_ordered_by_impressions_after_never(tmp_path):
    base = tmp_path / "per_asin"
    zero = [f"B0ZERO{i:04d}" for i in range(12)]
    degraded = [f"B0DEGR{i:04d}" for i in range(8)]
    ledger = {a: {"last_attempt": _iso(8), "written": False, "agy": "breaker"} for a in zero}
    for a in degraded:
        _exp(base, a, days_ago=8)
        ledger[a] = {"last_attempt": _iso(8), "written": True, "agy": "failed"}
    # 2 区分を混ぜて表示回数を振る (番号が小さいほど多い)
    ranked = [a for pair in zip(zero, degraded) for a in pair] + zero[8:]
    gsc = tmp_path / "gsc.jsonl"
    gsc.write_text("".join(
        json.dumps({"date": "2026-09-10", "page": f"https://x/products/{a.lower()}/",
                    "impressions": 100 - i}) + "\n"
        for i, a in enumerate(ranked)), encoding="utf-8")

    targets, report = _select(tmp_path, ledger, zero + ["B0NEVER001"], gsc=gsc)

    assert mine_experience.AGY_RETRY_PER_RUN == 5
    assert targets == ["B0NEVER001"] + ranked[:5]
    assert report["backlog_remaining"] == len(ranked) - 5


def test_waiting_agy_degraded_is_not_remined_as_stale(tmp_path):
    base = tmp_path / "per_asin"
    asin = "B0DEGRADE1"
    _exp(base, asin, days_ago=40)
    # 2 日前の取り直しは agy がまた止まっていて、ファイルを残した
    ledger = {asin: {"last_attempt": _iso(2), "written": False, "agy": "breaker", "degraded": True}}
    targets, report = _select(tmp_path, ledger, [asin])
    assert targets == []
    assert report["counts"] == {"fresh": 1}
    ledger[asin]["last_attempt"] = _iso(7)
    assert _select(tmp_path, ledger, [asin])[1]["selected"] == [{"asin": asin, "reason": "agy_degraded"}]


def test_kept_retry_counts_as_checked_not_stale(tmp_path):
    base = tmp_path / "per_asin"
    asin = "B0KEPT0001"
    _exp(base, asin, days_ago=40)
    ledger = {asin: {"last_attempt": _iso(1), "written": False, "agy": "ok", "kept": True}}
    assert _select(tmp_path, ledger, [asin])[0] == []
    ledger[asin]["last_attempt"] = _iso(31)
    assert _select(tmp_path, ledger, [asin])[1]["selected"] == [{"asin": asin, "reason": "stale"}]


def _run_retry(tmp_path, monkeypatch, *, agy, new_count, old_count=3, prev=None):
    """agy_degraded の取り直しを 1 件回し、(summary, ledger entry, 残った snippet 数, 掘った回数) を返す。"""
    asin = "B0DEGRADE1"
    base = tmp_path / "per_asin"
    (base / asin).mkdir(parents=True)
    old = {"asin": asin, "generated_at": _iso(10), "snippets": [{"text": "old"}] * old_count}
    (base / asin / "experience.json").write_text(json.dumps(old), encoding="utf-8")
    calls = []

    def fake_mine_asin(a, **kw):
        calls.append(a)
        if not new_count:
            return None
        return {"asin": a, "generated_at": "new", "snippets": [{"text": "new"}] * new_count}

    monkeypatch.setattr(mine_experience, "mine_asin", fake_mine_asin)
    monkeypatch.setattr(mine_experience, "_call_agy", lambda a, **kw: ([], agy))
    ledger = {asin: prev or {"last_attempt": _iso(10), "written": True, "agy": "breaker"}}
    summary = mine_experience.run([asin], base=base, ledger=ledger, reasons={asin: "agy_degraded"})
    left = json.loads((base / asin / "experience.json").read_text(encoding="utf-8"))["snippets"]
    return summary, ledger[asin], left, len(calls)


def test_retry_with_agy_still_down_keeps_file_and_degraded_mark(tmp_path, monkeypatch):
    summary, entry, left, calls = _run_retry(tmp_path, monkeypatch, agy="breaker", new_count=9)
    assert calls == 0
    assert [s["text"] for s in left] == ["old"] * 3
    assert entry["degraded"] is True and entry["written"] is False
    assert (summary["written"], summary["skipped"], summary["kept"]) == (0, 0, 1)


def test_degraded_mark_survives_repeated_outages(tmp_path, monkeypatch):
    prev = {"last_attempt": _iso(7), "written": False, "agy": "errored", "degraded": True}
    _, entry, _, _ = _run_retry(tmp_path, monkeypatch, agy="breaker", new_count=0, prev=prev)
    assert entry["degraded"] is True


def test_stale_refresh_hit_by_agy_outage_waits_instead_of_reselecting(tmp_path, monkeypatch):
    asin = "B0STALE001"
    base = tmp_path / "per_asin"
    _exp(base, asin, days_ago=40)

    def fake_mine_asin(a, **kw):
        kw["agy_fallback"]()  # 他の素材が 0 件なので agy を呼ぶ
        return None

    monkeypatch.setattr(mine_experience, "mine_asin", fake_mine_asin)
    monkeypatch.setattr(mine_experience, "_call_agy", lambda a, **kw: ([], "breaker"))
    ledger = {asin: {"last_attempt": _iso(40), "written": True, "agy": "ok"}}
    mine_experience.run([asin], base=base, ledger=ledger, reasons={asin: "stale"})

    assert ledger[asin]["degraded"] is True
    assert mine_experience.classify_target(
        asin, base=base, ledger=ledger, now=datetime.now(timezone.utc))[0] == "fresh"


def test_refresh_without_agy_call_is_kept_not_degraded(tmp_path, monkeypatch):
    asin = "B0STALE002"
    base = tmp_path / "per_asin"
    _exp(base, asin, days_ago=40)
    monkeypatch.setattr(mine_experience, "mine_asin", lambda a, **kw: None)
    ledger = {asin: {"last_attempt": _iso(40), "written": True, "agy": "ok"}}
    mine_experience.run([asin], base=base, ledger=ledger, reasons={asin: "stale"})

    assert ledger[asin]["kept"] is True and "degraded" not in ledger[asin]


@pytest.mark.parametrize("new_count", [0, 2])
def test_retry_never_replaces_with_less_material(tmp_path, monkeypatch, new_count):
    summary, entry, left, calls = _run_retry(tmp_path, monkeypatch, agy="ok", new_count=new_count)
    assert calls == 1
    assert [s["text"] for s in left] == ["old"] * 3
    assert entry["kept"] is True and "degraded" not in entry
    assert summary["kept"] == 1


@pytest.mark.parametrize("new_count", [3, 5])
def test_retry_overwrites_when_material_does_not_shrink(tmp_path, monkeypatch, new_count):
    summary, entry, left, _ = _run_retry(tmp_path, monkeypatch, agy="ok", new_count=new_count)
    assert [s["text"] for s in left] == ["new"] * new_count
    assert entry["written"] is True and "degraded" not in entry and "kept" not in entry
    assert (summary["written"], summary["kept"]) == (1, 0)


def test_selection_report_eta_counts_the_retry_cap(tmp_path, monkeypatch):
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    mine_experience.report_selection({
        "candidates": 40, "counts": {"agy_no_yield": 40}, "limit": 50, "backlog_remaining": 35,
        "selected": [{"asin": f"B0ZERO{i:04d}", "reason": "agy_no_yield"} for i in range(5)],
    })
    text = summary.read_text(encoding="utf-8")
    assert "最短 **7 run**" in text
    assert "対象 **40** 件のうち今回 **5** 件" in text


# --------------------------------------------------------------------------
# agy の出典のページを商品と突き合わせる
# --------------------------------------------------------------------------

class _PageSession:
    """URL -> 本文 (または例外・ステータス) の対応表で GET を模す。"""

    def __init__(self, pages):
        self.pages = pages

    def get(self, url, timeout=None, allow_redirects=None, headers=None):
        page = self.pages[url]
        if isinstance(page, Exception):
            raise page
        resp = requests.Response()
        resp.url = url
        resp.status_code = page if isinstance(page, int) else 200
        resp.headers["Content-Type"] = "text/html; charset=utf-8"
        resp._content = b"" if isinstance(page, int) else f"<title>{page}</title>".encode()
        return resp


_FRENZY = "壽屋(KOTOBUKIYA) トランスフォーマー フレンジー アクションフィギュア ノンスケール 塗装済み可動フィギュア"
_OK, _OTHER, _CLOSED = "https://a.example.jp/ok", "https://b.example.jp/other", "https://c.example.jp/403"
_AGY_PAGES = {
    _OK: "壽屋 トランスフォーマー フレンジー アクションフィギュアのレビュー",
    _OTHER: "コトブキヤ トランスフォーマー美少女 コンボイ ノンスケール 可動フィギュア",
    _CLOSED: 403,
}


def _gather_with_matcher(monkeypatch, out, pages=None):
    from product_page_match import Catalog, ProductPageMatcher
    monkeypatch.setattr("scripts.mine_experience.subprocess.run",
                        lambda cmd, **kw: _FakeCompletedProcess(returncode=0, stdout=out))
    series = [f"壽屋 トランスフォーマー 商品{i} ノンスケール 塗装済み可動フィギュア" for i in range(5)]
    breaker = mine_experience.AgyCircuitBreaker()
    got = gather_antigravity(
        "フレンジー", "コトブキヤ", session=_PageSession(pages or _AGY_PAGES), breaker=breaker,
        matcher=ProductPageMatcher(_FRENZY, Catalog([_FRENZY, *series])))
    return got, breaker.summary()


def test_agy_material_is_dropped_when_every_source_is_another_product(monkeypatch):
    got, agy = _gather_with_matcher(monkeypatch, f"* 関節が緩い。 出典: {_OTHER}\n* 高い。 出典: {_CLOSED}")
    assert got == []
    assert (agy["ok"], agy["failed"]) == (1, 0)  # 応答はしたので、停止には数えない


def test_agy_material_without_any_source_is_dropped(monkeypatch):
    got, _ = _gather_with_matcher(monkeypatch, "* 関節が緩いという声があります。")
    assert got == []


def test_agy_material_keeps_only_lines_whose_source_is_the_product(monkeypatch):
    got, _ = _gather_with_matcher(
        monkeypatch,
        f"* 造形が良い。 出典: {_OK}\n* 関節が緩い。 出典: {_OTHER}\n* 高い。 出典: {_CLOSED}\n* 出典の無い話。")
    assert got[0]["text"] == "* 造形が良い。"
    assert got[0]["source_urls"] == [_OK]


def test_keep_sourced_lines_handles_source_on_its_own_line():
    text = f"* 造形が良い。\n  出典: {_OK}\n* 関節が緩い。\n  出典: {_OTHER}"
    assert mine_experience.keep_sourced_lines(text, {_OK}) == f"* 造形が良い。\n  出典: {_OK}"
    # 前置きと出典の無い項目は、次の項目の出典を借りない
    mixed = f"口コミをまとめました。\n\n* 出典の無い話。\n* 造形が\n  良い。 出典: {_OK}\n* 関節が緩い。 出典: {_OTHER}"
    assert mine_experience.keep_sourced_lines(mixed, {_OK}) == f"* 造形が\n  良い。 出典: {_OK}"
    linked = f"* 造形が良い。 出典: {_OTHER}\n  出典2: [ブログ]({_OK})\n* 高い。 出典: {_OTHER}"
    assert mine_experience.keep_sourced_lines(linked, {_OK}).splitlines()[0].startswith("* 造形が良い。")
    both = f"* 造形が良い。\n出典: {_OTHER}\n出典: {_OK}\n* 高い。 出典: {_OTHER}"
    assert mine_experience.keep_sourced_lines(both, {_OK}) == f"* 造形が良い。\n出典: {_OTHER}\n出典: {_OK}"


def test_page_text_survives_non_html_and_broken_charset():
    for ctype, body, want in (
        ("application/pdf", b"%PDF", ""),
        ("text/html; charset=idna", b"\xff\xfe" * 9, ""),
        ('text/html; CHARSET="Shift_JIS"', "積み木".encode("shift_jis"), "積み木"),
    ):
        resp = requests.Response()
        resp.url, resp._content = _OK, body
        resp.headers["Content-Type"] = ctype
        assert mine_experience._page_text(resp).strip() == want


def test_run_does_not_retry_early_when_agy_sources_were_rejected(tmp_path, monkeypatch):
    """捨てた回を「agy が止まっていた」に数えると、7 日ごとに呼び直して枠を使う。"""
    import scripts.mine_experience as mod
    asin = "B0REJECT01"
    (tmp_path / asin).mkdir()
    (tmp_path / asin / "amazon.json").write_text(
        json.dumps({"item": {"asin": asin, "title": _FRENZY}}, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(mod, "DEFAULT_AMAZON_JSON", tmp_path / "none.json")
    monkeypatch.setattr("scripts.mine_experience.subprocess.run", lambda cmd, **kw: _FakeCompletedProcess(
        returncode=0, stdout=f"* 高い。 出典: {_CLOSED}"))
    monkeypatch.setattr(mod, "make_session", lambda url: (
        _PageSession(_AGY_PAGES), type("D", (), {"summary": lambda self: {"hosts": [], "skipped_requests": 0}})()))
    monkeypatch.setattr(mod, "mine_asin", lambda a, **kw: kw["agy_fallback"]() or None)
    ledger = {}
    summary = mod.run([asin], base=tmp_path, ledger=ledger)
    assert summary["agy_unsourced"] == 1
    assert (ledger[asin]["agy"], ledger[asin]["agy_unsourced"]) == ("ok", True)
    now = mod._parse_iso(ledger[asin]["last_attempt"])
    for days, want in ((mod.AGY_DEGRADED_REFRESH_DAYS, "no_yield_recent"), (mod.NO_YIELD_RETRY_DAYS, "no_yield_retry")):
        assert mod.classify_target(asin, base=tmp_path, ledger=ledger, now=now + timedelta(days=days))[0] == want


def _name_for_agy(title, product_name):
    from product_page_match import Catalog, ProductPageMatcher
    series = [f"壽屋 トランスフォーマー 商品{i} アクションフィギュア" for i in range(5)]
    return mine_experience.agy_product_name(
        title, product_name, ProductPageMatcher(title, Catalog([title, *series]), brands=("壽屋",)))


def test_agy_name_uses_the_title_when_the_short_name_lost_the_product():
    assert _name_for_agy(_FRENZY, "壽屋 トランスフォーマー アクションフィギュア") == _FRENZY


def test_agy_name_stays_short_when_it_identifies_the_product():
    short = "壽屋 トランスフォーマー フレンジー"
    assert _name_for_agy(_FRENZY, short) == short


def test_agy_name_drops_promotions_and_is_capped():
    title = "【正規品】壽屋 トランスフォーマー｜フレンジー " + "アクションフィギュア " * 20
    name = _name_for_agy(title, "壽屋 トランスフォーマー")
    assert name.startswith("壽屋 トランスフォーマー フレンジー アクションフィギュア")
    assert len(name) <= mine_experience.AGY_NAME_MAX_CHARS
    assert name.endswith("アクションフィギュア")  # 語の途中で切らない


def test_agy_name_does_not_lose_words_when_cut():
    # 題の後ろの型番は、短い名前から補う
    title = "壽屋 トランスフォーマー " + "アクションフィギュア " * 20 + "KB-1"
    assert _name_for_agy(title, "壽屋 トランスフォーマー KB-1").endswith("アクションフィギュア KB-1")
    # 空白が先頭の近くにしか無い題は、語の途中でも上限まで残す
    name = _name_for_agy("壽屋 " + "あ" * 200, "壽屋")
    assert len(name) == mine_experience.AGY_NAME_MAX_CHARS


def test_call_agy_asks_with_the_title_when_the_short_name_is_ambiguous(tmp_path, monkeypatch):
    import scripts.mine_experience as mod
    from product_page_match import Catalog
    monkeypatch.setattr(mod, "resolve_product_identity",
                        lambda asin, base=None: (_FRENZY, "壽屋 トランスフォーマー", "コトブキヤ"))
    asked = []
    monkeypatch.setattr(mod, "gather_antigravity", lambda name, brand, **kw: asked.append(name) or [])
    series = [f"壽屋 トランスフォーマー 商品{i}" for i in range(5)]
    for catalog in (lambda: Catalog([_FRENZY, *series]), None):
        mod._call_agy("B0NAME0001", base=tmp_path, session=None, breaker=mine_experience.AgyCircuitBreaker(),
                      timing=TimingTracker(), catalog=catalog)
    assert asked == [_FRENZY, "壽屋 トランスフォーマー"]


# --- 別の商品の話に印を付ける (navi-brain#308) ---

def _mark(responses, snippets):
    from scripts.mine_experience import mark_other_product
    return mark_other_product(
        snippets, "はじめての積み木", ollama_url="http://x", model="m", session=_FakeSession(responses))


def _gemma(obj):
    return _FakeResponse({"response": obj if isinstance(obj, str) else json.dumps(obj)})


def test_mark_other_product_marks_only_listed_snippets_and_keeps_text():
    sn = [{"text": "よく積める"}, {"text": "ラジコンが速い"}]
    out = _mark([_gemma({"other": [{"no": 2, "product": "ラジコン"}]}), _gemma({"verdict": "different"})], sn)
    assert out == [{"text": "よく積める"}, {"text": "ラジコンが速い", "about_other": "ラジコン"}]
    assert "about_other" not in sn[1]


@pytest.mark.parametrize("inner", ["{}", '{"other": []}', '{"other": [{"no": 9}]}', "壊れた JSON",
                                   '{"other": ["2"]}', '[]', '{"other": [{"product": "x"}]}'])
def test_mark_other_product_keeps_all_when_nothing_or_broken(inner):
    sn = [{"text": "a"}, {"text": "b"}]
    assert _mark([_gemma(inner)], sn) == sn


@pytest.mark.parametrize("second", ['{"verdict": "same"}', "{}", "壊れた JSON"])
def test_mark_other_product_needs_confirmation(second):
    sn = [{"text": "a"}]
    assert _mark([_gemma({"other": [{"no": 1, "product": "x"}]}), _gemma(second)], sn) == sn


def test_mark_other_product_survives_a_bad_row_and_one_failed_confirmation():
    sn = [{"text": "a"}, {"text": "b"}]
    out = _mark([_gemma({"other": ["x", {"product": "y"}, {"no": "1"}, {"no": 2, "product": "z"}]}),
                 _FakeResponse(status=500, text="x"), _gemma({"verdict": "different"})], sn)
    assert out == [{"text": "a"}, {"text": "b", "about_other": "z"}]


def test_mark_other_product_keeps_all_on_http_error():
    assert _mark([_FakeResponse(status=500, text="x")], [{"text": "a"}]) == [{"text": "a"}]


def test_mark_other_product_skips_call_when_empty():
    assert _mark([], []) == []
