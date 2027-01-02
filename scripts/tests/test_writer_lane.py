"""writer_lane (navi-brain#170 の K8 記事レーン) のテスト。

gh・git・agy・Web は一切呼ばない (Env に偽物を入れる)。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import article_writer  # noqa: E402
import build_jules_prompt as bjp  # noqa: E402
import writer_lane as wl  # noqa: E402

TODAY = "2026-11-15"
NOW = dt.datetime(2026, 11, 14, 17, 30, tzinfo=dt.timezone.utc)  # 2026-11-15 02:30 JST
A1, A2, A3 = "B0AAAAAAA1", "B0BBBBBBB2", "B0CCCCCCC3"
CITABLE = ["https://review.example.jp/a", "https://blog.example.com/b"]


def proc(rc=0, out="", err=""):
    return subprocess.CompletedProcess([], rc, out, err)


class FakeWorld:
    """gh / git / python の呼び出しを記録し、決めた結果を返す。"""

    def __init__(self):
        self.calls = []
        self.locks = set()
        self.gate_rc = 0
        self.gate_out = "[OK] x score=97 (40/40 checks)\n"
        self.schema_rc = 0
        self.fail_lock = set()
        self.pr_count = 0
        self.closed = []
        self.open_titles = []
        self.private_rc = 0
        self.facts_rc = 0

    def __call__(self, argv, input=None, **kw):
        self.calls.append((list(argv), input))
        if argv[0] == "gh":
            return self.gh(argv[1:], input)
        if argv[0] == "git":
            return proc()
        if "validate_json.py" in " ".join(argv):
            return proc(self.schema_rc, "", "schema error: missing slug")
        if "quality_gate.py" in " ".join(argv):
            return proc(self.gate_rc, self.gate_out)
        if "record_asin_origin.py" in " ".join(argv):
            return proc()
        if "private_analytics.py" in " ".join(argv):
            return proc(self.private_rc, "", "clone failed")
        if "play_facts.py" in " ".join(argv):
            if self.facts_rc == 0 and "--asin" in argv:
                p = Path("data/raw/per_asin") / argv[-1] / "play_facts.json"
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("{}", encoding="utf-8")
            return proc(self.facts_rc, "", "AI が応答しません")
        if any(x in " ".join(argv) for x in ("maker_evidence.py", "official_lists.py", "awards.py", "award_match.py")):
            return proc()
        raise AssertionError(f"unexpected command {argv}")

    def gh(self, a, input_text):
        if a[:2] == ["pr", "list"]:
            if "open" in a:
                return proc(0, json.dumps([{"title": t} for t in self.open_titles]))
            if "closed" in a:
                return proc(0, json.dumps(self.closed))
            return proc(0, "[]")
        if a[0] == "api" and "matching-refs" in a[1]:
            return proc(0, "".join(f"refs/heads/jules-lock/{x}\n" for x in self.locks))
        if a[0] == "api" and a[1].endswith("git/refs/heads/main"):
            return proc(0, "mainsha\n")
        if a[0] == "api" and "/git/commits/" in a[1]:
            return proc(0, "treesha\n")
        if a[:3] == ["api", "-X", "POST"] and a[3].endswith("git/commits"):
            return proc(0, "lockcommit\n")
        if a[:3] == ["api", "-X", "POST"] and a[3].endswith("git/refs"):
            ref = [x for x in a if x.startswith("ref=")][0]
            asin = ref.rsplit("/", 1)[-1]
            if asin in self.fail_lock or asin in self.locks:
                return proc(1, "", "Reference already exists")
            self.locks.add(asin)
            return proc(0, "{}")
        if a[:3] == ["api", "-X", "DELETE"]:
            self.locks.discard(a[3].rsplit("/", 1)[-1])
            return proc(0)
        if a[:2] == ["pr", "create"]:
            self.pr_count += 1
            return proc(0, f"https://github.com/omochairo/amazon/pull/{9000 + self.pr_count}\n")
        if a[:2] == ["pr", "merge"]:
            return proc(0)
        if a[:2] == ["issue", "comment"]:
            return proc(0, "https://github.com/omochairo/amazon-navi-brain/issues/1#c")
        raise AssertionError(f"unexpected gh {a}")

    def gh_cmds(self, *prefix):
        return [c for c, _ in self.calls if c[0] == "gh" and c[1:1 + len(prefix)] == list(prefix)]


def article(asin, sources=None, extra_url=None):
    a = {"slug": f"{TODAY}-{asin}", "date": f"{TODAY}T10:00:00+09:00", "title": "t",
         "product": {"prices": {"amazon": {"url": f"https://www.amazon.co.jp/dp/{asin}/?tag=x-22"}}},
         "sources": sources if sources is not None else [
             {"id": "src-1", "url": CITABLE[0]}, {"id": "src-2", "url": CITABLE[1]},
             {"id": "src-3", "url": f"https://www.amazon.co.jp/dp/{asin}/"}]}
    if extra_url:
        a["narrative"] = {"intro": f"詳しくは {extra_url} を参照"}
    return a


def wresult(art=None, error="", web_calls=0, reset_s=None, text="```json {} ```"):
    return article_writer.WriteResult(
        ok=art is not None and not error, article=art, text=text, error=error, error_text=error,
        usage={"total_tokens": 100000}, secs=200.0, backend="agy", model="gemini-4-hydrogen-high",
        reset_s=reset_s, conversation_id="cid", tool_calls={"read_file": 2}, web_calls=web_calls)


class Writer:
    def __init__(self, results):
        self.results = list(results)
        self.calls = []

    def __call__(self, prompt, **kw):
        self.calls.append(kw)
        r = self.results.pop(0)
        return r(kw) if callable(r) else r


@pytest.fixture()
def lane(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    (repo / "data" / "articles").mkdir(parents=True)
    # テストの ASIN は「古い商品」の形なので、navi-brain#301 の絞り込みは test_navi301_selection.py だけで見る
    monkeypatch.setattr(wl, "worth_effort", lambda asin, cluster=False: True)
    monkeypatch.chdir(repo)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "nolocal"))
    state = tmp_path / "state"
    world = FakeWorld()
    sites = {A1: 2, A2: 2, A3: 2}

    def fake_precheck(asin, fetch, cand=None, page_blocks=None):
        n = sites.get(asin, 2)
        cit = CITABLE[:n]
        return {"third": [], "prior": []}, {u: ("ok", "x", ["33506"], 200) for u in cit}, cit, \
            [f"site{i}" for i in range(n)]

    monkeypatch.setattr(wl, "precheck", fake_precheck)
    # 出典の状態 (P1b) が読む候補 URL。事前チェックは上の偽物なので、候補は空でよい
    monkeypatch.setattr(bjp, "source_candidates", lambda asin, no_web=False: {
        "mall": [], "third": [], "prior": [], "dead": set(), "news": set(), "first_party": set(), "asin": asin})
    monkeypatch.setattr(bjp, "build_prompt", lambda asin, **kw: (
        f"PROMPT {asin} https://www.amazon.co.jp/dp/{asin}/ {CITABLE[0]} {CITABLE[1]} "
        f"https://m.media-amazon.com/images/I/x.jpg"))
    picked = {"origins": [{"asin": A1, "pool": "ranking", "source_keyword": None},
                          {"asin": A2, "pool": "keyword", "source_keyword": "kw"},
                          {"asin": A3, "pool": "ranking", "source_keyword": None}]}
    import article_pick
    seen = {}

    def fake_pick(existing, seed):
        seen["existing"] = set(existing)
        seen["closed_path"] = __import__("os").environ.get("CLOSED_ARTICLE_PRS")
        seen["rewrite_cap"] = __import__("os").environ.get("REWRITE_PICKS_PER_RUN")
        return list(picked["origins"])

    monkeypatch.setattr(article_pick, "pick_from_repo", fake_pick)

    def run(writer, *extra, clock=NOW):
        env = wl.Env(runner=world, writer=writer, python="py",
                     clock=clock if callable(clock) else (lambda: clock))
        ap = ["run", "--state-dir", str(state)] + list(extra)
        if "--material-wait-days" not in extra:
            # #4841 B の素材待ちは既定で有効。既存のテストは待たない前提で書いてあるので切る
            ap += ["--material-wait-days", "0"]
        args = parse(ap)
        return wl.cmd_run(args, env)

    return SimpleNamespace(repo=repo, state=state, world=world, sites=sites, run=run,
                           picked=picked, seen=seen)


def parse(argv):
    import argparse
    # main() の引数定義をそのまま使う
    captured = {}

    def fake_run(args, env):
        captured["args"] = args
        return 0

    orig = wl.cmd_run
    wl.cmd_run = fake_run
    try:
        wl.main(argv)
    finally:
        wl.cmd_run = orig
    return captured["args"]


def ledger(lane):
    return wl.read_ledger(lane.state)


def events(lane, name):
    return [r for r in ledger(lane) if r["event"] == name]


def test_pass_first_try_makes_pr_and_keeps_lock(lane):
    w = Writer([wresult(article(A1))])
    assert lane.run(w, "--max-articles", "1") == 0
    prs = events(lane, "pr")
    assert len(prs) == 1 and prs[0]["asin"] == A1 and prs[0]["attempts"] == 1 and prs[0]["score"] == 97
    create = lane.world.gh_cmds("pr", "create")
    title = create[0][create[0].index("--title") + 1]
    assert title == f"[k8-writer] 記事生成: {A1}"
    body = Path(create[0][create[0].index("--body-file") + 1]).read_text(encoding="utf-8")
    assert "PROMPT" not in body and "review.example.jp" not in body and "navi-brain#170" in body
    # ロックは 05 が外すので残す
    assert A1 in lane.world.locks
    gits = [c for c, _ in lane.world.calls if c[0] == "git"]
    assert gits[0] == ["git", "fetch", "origin", "main"] and gits[1][:3] == ["git", "switch", "-C"]
    assert ["git", "switch", "--discard-changes", "--detach", "origin/main"] in gits
    # 記事ファイルは LF・末尾改行なし
    raw = (lane.repo / "data" / "articles" / f"{TODAY}-{A1}.json").read_bytes()
    assert b"\r\n" not in raw and not raw.endswith(b"\n")
    # 出自台帳の PR (pool があるもの)
    assert len(lane.world.gh_cmds("pr", "merge")) == 1
    end = events(lane, "run_end")[-1]
    assert end["prs"] == 1 and end["calls"] == 1


def test_private_analytics_pulled_and_failure_does_not_stop_lane(lane, capsys):
    """GSC の表示回数は private の置き場から取り込む。取れなくても記事は書き、記録と警告を残す。"""
    lane.world.private_rc = 1
    w = Writer([wresult(article(A1))])
    assert lane.run(w, "--max-articles", "1") == 0
    assert any("private_analytics.py" in " ".join(c) and c[-1] == "pull" for c, _ in lane.world.calls)
    ev = events(lane, "private_analytics")
    assert ev and ev[0]["ok"] is False
    assert len(events(lane, "pr")) == 1
    assert "private analytics" in capsys.readouterr().err


def test_rewrite_with_feedback_then_pass(lane):
    bad = article(A1, extra_url="https://made-up.example.org/x")
    w = Writer([wresult(bad), wresult(article(A1))])
    lane.run(w, "--max-articles", "1")
    assert len(w.calls) == 2
    assert w.calls[0]["feedback"] is None and "url_not_in_prompt" in w.calls[1]["feedback"]
    assert w.calls[1]["previous_text"]
    assert events(lane, "pr")[0]["attempts"] == 2


def test_failed_twice_releases_lock_and_records(lane):
    lane.world.gate_rc = 2
    lane.world.gate_out = "[NG] x score=88 (38/40 checks)\n    - sources_v5: 非販売 1 サイト\n"
    w = Writer([wresult(article(A1)), wresult(article(A1))])
    lane.run(w, "--max-articles", "1", "--max-prechecks", "1")
    f = events(lane, "failed")
    assert len(f) == 1 and f[0]["reasons"] == ["quality_gate:sources_v5"]
    assert A1 not in lane.world.locks
    assert lane.world.gh_cmds("pr", "create") == []
    assert "sources_v5" in w.calls[1]["feedback"]


def test_url_rules(lane):
    allowed = wl.urls_in_text(f"x https://www.amazon.co.jp/dp/{A1}/ {CITABLE[0]}/ {CITABLE[1]}")
    ok = article(A1)
    assert wl.check_urls(ok, A1, allowed, CITABLE) == []
    # Amazon の dp はタグ違いでも通る
    tagged = article(A1, sources=[{"id": "s", "url": f"https://amazon.co.jp/dp/{A1}?tag=other-22"}])
    assert wl.check_urls(tagged, A1, allowed, CITABLE) == []
    made_up = article(A1, extra_url="https://made-up.example.org/x。")
    names = [n for n, _ in wl.check_urls(made_up, A1, allowed, CITABLE)]
    assert names == ["url_not_in_prompt"]
    # プロンプトにはあるが抜粋で確かめていない非販売の出典
    allowed2 = allowed | {wl.normalize_url("https://weak.example.net/c")}
    weak = article(A1, sources=[{"id": "s", "url": "https://weak.example.net/c"}])
    assert [n for n, _ in wl.check_urls(weak, A1, allowed2, CITABLE)] == ["source_not_citable"]
    # 販売ページ (楽天) はプロンプトにあれば通る
    rk = "https://item.rakuten.co.jp/shop/x/"
    sale = article(A1, sources=[{"id": "s", "url": rk}])
    assert wl.check_urls(sale, A1, allowed | {wl.normalize_url(rk)}, CITABLE) == []


def test_web_calls_fail(lane):
    w = Writer([wresult(article(A1), web_calls=1), wresult(article(A1), web_calls=1)])
    lane.run(w, "--max-articles", "1", "--max-prechecks", "1")
    assert events(lane, "failed")[0]["reasons"] == ["web_calls"]


def test_skip_when_sources_short(lane):
    lane.sites[A1] = 1
    w = Writer([wresult(article(A2))])
    lane.run(w, "--max-articles", "1")
    assert [r["asin"] for r in events(lane, "skip_sources")] == [A1]
    assert events(lane, "pr")[0]["asin"] == A2
    assert len(w.calls) == 1


def test_lock_busy_skips(lane):
    lane.world.fail_lock.add(A1)
    w = Writer([wresult(article(A2))])
    lane.run(w, "--max-articles", "1")
    assert [r["asin"] for r in events(lane, "lock_busy")] == [A1]
    assert events(lane, "pr")[0]["asin"] == A2


def test_quota_stops_run_and_next_run_is_gated(lane):
    w = Writer([wresult(error="quota", reset_s=3600)])
    assert lane.run(w, "--max-articles", "3") == 3
    assert len(w.calls) == 1 and A1 not in lane.world.locks
    q = json.loads((lane.state / "quota_until.json").read_text(encoding="utf-8"))
    assert q["until"] == pytest.approx(NOW.timestamp() + 3600)
    w2 = Writer([])
    lane.run(w2, clock=NOW + dt.timedelta(minutes=30))
    assert events(lane, "gate")[-1]["reason"].startswith("lane quota wait")
    assert w2.calls == []
    # 待ちが過ぎれば書く
    w3 = Writer([wresult(article(A1))])
    lane.run(w3, "--max-articles", "1", clock=NOW + dt.timedelta(hours=2))
    assert len(w3.calls) == 1


def test_quota_wait_is_capped(lane):
    w = Writer([wresult(error="quota", reset_s=173021)])
    lane.run(w)
    q = json.loads((lane.state / "quota_until.json").read_text(encoding="utf-8"))
    assert q["until"] == pytest.approx(NOW.timestamp() + 24 * 3600)


def test_mcp_quota_file_gates(lane, tmp_path, monkeypatch):
    d = tmp_path / "local" / "agy"
    d.mkdir(parents=True)
    (d / "quota.json").write_text(json.dumps({wl.DEFAULT_MODEL: NOW.timestamp() + 60}))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    w = Writer([])
    lane.run(w)
    assert "agy MCP recorded quota" in events(lane, "gate")[-1]["reason"]


def test_daily_caps(lane):
    w = Writer([wresult(article(A1)), wresult(article(A2)), wresult(article(A3))])
    lane.run(w, "--max-articles", "2")
    assert len(events(lane, "pr")) == 2
    w2 = Writer([])
    lane.run(w2, "--max-articles", "2", clock=NOW + dt.timedelta(hours=1))
    assert events(lane, "gate")[-1]["reason"].startswith("daily articles")
    # 呼び出し回数の上限 (同じ日)
    w3 = Writer([])
    lane.run(w3, "--max-articles", "9", "--max-calls", "2", clock=NOW + dt.timedelta(hours=2))
    assert events(lane, "gate")[-1]["reason"].startswith("daily calls")
    w4 = Writer([])
    lane.run(w4, "--max-articles", "9", "--max-tokens", "150000", clock=NOW + dt.timedelta(hours=3))
    assert events(lane, "gate")[-1]["reason"].startswith("daily tokens")


def test_failed_asins_feed_cooldown_and_exclusions(lane):
    lane.world.gate_rc = 2
    lane.world.gate_out = "    - sources_v5: x\n"
    lane.run(Writer([wresult(article(A1)), wresult(article(A1))]), "--max-articles", "1", "--max-prechecks", "1")
    lane.world.gate_rc = 0
    lane.world.closed = [{"title": "Add article JSON for B0ZZZZZZZ9", "closedAt": "2026-11-10T00:00:00Z"}]
    lane.world.open_titles = [f"feat: add JSON for {A3}"]
    lane.world.locks.add("B0LOCKED01")
    # 直近に出典不足で外した ASIN (台帳の skip_sources) も除外する
    with open(lane.state / "ledger.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": wl.iso(NOW), "jst_date": TODAY, "run_id": "x",
                            "event": "skip_sources", "asin": A2}) + "\n")
    (lane.repo / "data" / "articles" / "2026-01-01-B0EXIST001.json").write_text("{}")
    (lane.repo / "data" / "articles" / "2026-01-01-B0SIDE0001.seo.json").write_text("{}")
    lane.run(Writer([wresult(article(A1))]), "--max-articles", "1", clock=NOW + dt.timedelta(hours=1))
    rows = json.loads(Path(lane.seen["closed_path"]).read_text(encoding="utf-8"))
    assert {"title": f"[k8-writer] 不合格: {A1}", "closedAt": events(lane, "failed")[0]["ts"]} in rows
    assert any("B0ZZZZZZZ9" in r["title"] for r in rows)
    ex = lane.seen["existing"]
    assert {"B0EXIST001", A3, "B0LOCKED01", A2} <= ex  # A2 は出典不足で直近に外した
    assert "B0SIDE0001" not in ex
    assert lane.seen["rewrite_cap"] == "0"


def test_dry_run_no_lock_no_pr(lane):
    w = Writer([wresult(article(A1)), wresult(article(A2))])
    lane.run(w, "--dry-run", "--max-articles", "2")
    assert lane.world.locks == set()
    assert lane.world.gh_cmds("pr", "create") == []
    assert [r["asin"] for r in events(lane, "pass")] == [A1, A2]
    assert (lane.state / "runs").exists()
    saved = list((lane.state / "runs").glob(f"*/{A1}/article.json"))
    assert saved and json.loads(saved[0].read_text(encoding="utf-8"))["slug"] == f"{TODAY}-{A1}"


def test_crash_releases_lock(lane, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(wl, "check_article", boom)
    w = Writer([wresult(article(A1))])
    assert lane.run(w) == 1
    assert A1 not in lane.world.locks
    err = events(lane, "error")[-1]
    assert err["stage"] == "crash" and "boom" in err["detail"]
    assert events(lane, "run_end")[-1]["errors"] == 1


def test_writer_errors(lane):
    w = Writer([wresult(error="timeout"), wresult(article(A2))])
    lane.run(w, "--max-articles", "1")
    assert events(lane, "error")[0]["error"] == "timeout" and A1 not in lane.world.locks
    assert events(lane, "pr")[0]["asin"] == A2
    w2 = Writer([wresult(error="auth")])
    lane.run(w2, "--max-articles", "5", clock=NOW + dt.timedelta(days=1))
    assert len(w2.calls) == 1  # 認証切れはその回をやめる


def test_refusal_on_rewrite_is_recorded_as_refused(lane):
    """navi-brain#170 R4: 1 回目は記事として読めて出典不足、2 回目は書き手が断って JSON を出さない。
    parse でなく、本当の原因 (1 回目の理由) と refused を残す。"""
    lane.world.gate_rc = 2
    lane.world.gate_out = "[NG] x score=88 (38/40 checks)\n    - sources_v5: 非販売 0 サイト\n"
    w = Writer([wresult(article(A1)), wresult(error="parse", text="この材料では直せません。")])
    lane.run(w, "--max-articles", "1", "--max-prechecks", "1")
    f = events(lane, "failed")
    assert len(f) == 1 and f[0]["reasons"] == ["quality_gate:sources_v5", "refused"]
    assert "この材料では直せません" in f[0]["details"]


def test_parse_twice_stays_parse(lane):
    w = Writer([wresult(error="parse"), wresult(error="parse")])
    lane.run(w, "--max-articles", "1", "--max-prechecks", "1")
    assert events(lane, "failed")[0]["reasons"] == ["parse"]


def test_parse_error_gets_one_rewrite(lane):
    w = Writer([wresult(error="parse"), wresult(article(A1))])
    lane.run(w, "--max-articles", "1")
    assert "記事 JSON として読めなかった" in w.calls[1]["feedback"]
    assert len(events(lane, "pr")) == 1


def test_open_pr_list_failure_crashes_without_writing(lane):
    orig = lane.world.gh

    def gh(a, inp):
        if a[:2] == ["pr", "list"] and "open" in a:
            return proc(1, "", "network")
        return orig(a, inp)

    lane.world.gh = gh
    w = Writer([])
    assert lane.run(w) == 1
    assert w.calls == []


def test_report_warnings_and_table(lane):
    lane.run(Writer([wresult(article(A1))]), "--max-articles", "1")
    report = wl.build_report(ledger(lane), {"https://github.com/omochairo/amazon/pull/9001": "MERGED"},
                             NOW + dt.timedelta(hours=1))
    assert report.startswith("## 記事レーン（k8-writer）")
    assert "| 2026-11-15 | 1 | 1 | 1 | 1 | 1 | 0 |" in report
    # 3 日後: 直近 2 日 PR 0 本で ⚠
    later = NOW + dt.timedelta(days=3)
    lane.run(Writer([wresult(error="quota", reset_s=60)]), clock=later)
    r2 = wl.build_report(ledger(lane), {}, later)
    assert r2.startswith("## ⚠ ") and "枠切れ" in r2 and "直近 2 日" in r2
    # gh が取れないとき
    r3 = wl.build_report(ledger(lane), None, later)
    assert "取得できなかった" in r3


def test_report_crash_warning(lane, monkeypatch):
    monkeypatch.setattr(wl, "check_article", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
    lane.run(Writer([wresult(article(A1))]))
    assert "例外で落ちた" in wl.build_report(ledger(lane), {}, NOW)


def test_report_post(lane):
    lane.run(Writer([wresult(article(A1))]), "--max-articles", "1")
    env = wl.Env(runner=lane.world, clock=lambda: NOW)
    args = SimpleNamespace(state_dir=str(lane.state), issue=7, brain_slug="omochairo/amazon-navi-brain",
                           repo_slug="omochairo/amazon", days=7, post=True)
    assert wl.cmd_report(args, env) == 0
    c = lane.world.gh_cmds("issue", "comment")[0]
    assert c[3] == "7" and c[c.index("-R") + 1] == "omochairo/amazon-navi-brain"


def test_forced_asin_skips_pick(lane):
    w = Writer([wresult(article(A3))])
    lane.run(w, "--asin", A3, "--max-articles", "1")
    assert "existing" not in lane.seen
    assert events(lane, "pr")[0]["asin"] == A3
    assert lane.world.gh_cmds("pr", "merge") == []  # pool が空なら出自台帳は出さない


def test_is_sale_source_by_host_not_substring():
    # クエリに販売サイト名を含む第三者の URL は販売扱いにしない (抜粋の照合をすり抜けない)
    assert not wl.is_sale_source({"url": "https://blog.example.com/a?from=amazon.co.jp"})
    assert wl.is_sale_source({"url": "https://item.rakuten.co.jp/shop/x/"})
    assert wl.is_sale_source({"url": "https://www.amazon.co.jp/s?k=x"})
    assert not wl.is_sale_source({"url": ""})


def test_run_stops_when_jst_date_changes(lane):
    # 23:50 JST に始まり、1 本目を書いている間に日付が変わった
    t = {"now": dt.datetime(2026, 11, 15, 14, 50, tzinfo=dt.timezone.utc)}

    def first(kw):
        t["now"] = t["now"] + dt.timedelta(minutes=20)
        return wresult(article(A1))  # 23:50 JST の日付 (TODAY) で書いた記事

    w = Writer([first, wresult(article(A2))])
    lane.run(w, "--max-articles", "5", "--dry-run", clock=lambda: t["now"])
    assert len(w.calls) == 1
    assert any(e.get("reason") == "JST date changed during run" for e in events(lane, "gate"))


def test_rewrites_are_picked_first_when_enabled(lane):
    """navi-brain#170 B1: --max-rewrites で書き直し待ちを除外から外し、先頭に回す。"""
    rq_dir = lane.repo / "data" / "rewrite_queue"
    rq_dir.mkdir(parents=True)
    (rq_dir / "B0REWRITE1.json").write_text(json.dumps(
        {"asin": "B0REWRITE1", "old_slug": "2026-06-01-B0REWRITE1", "requested_at": "2026-11-10T00:00:00Z"}))
    (lane.repo / "data" / "articles" / "2026-06-01-B0REWRITE1.json").write_text("{}")
    # 書き直し済み (新しい日付の本文がある) の印は候補に戻さない
    (rq_dir / "B0DONE0001.json").write_text(json.dumps(
        {"asin": "B0DONE0001", "old_slug": "2026-06-01-B0DONE0001", "requested_at": "2026-11-10T00:00:00Z"}))
    (lane.repo / "data" / "articles" / "2026-06-01-B0DONE0001.json").write_text("{}")
    (lane.repo / "data" / "articles" / "2026-11-12-B0DONE0001.json").write_text("{}")
    (rq_dir / "B0REWRITE2.json").write_text(json.dumps(
        {"asin": "B0REWRITE2", "old_slug": "2026-06-01-B0REWRITE2", "requested_at": "2026-11-10T00:00:00Z"}))
    (lane.repo / "data" / "articles" / "2026-06-01-B0REWRITE2.json").write_text("{}")
    # 進行中 (ロック中) の書き直し待ちは除外のまま
    (rq_dir / "B0LOCKED01.json").write_text(json.dumps(
        {"asin": "B0LOCKED01", "old_slug": "2026-06-01-B0LOCKED01", "requested_at": "2026-11-10T00:00:00Z"}))
    (lane.repo / "data" / "articles" / "2026-06-01-B0LOCKED01.json").write_text("{}")
    lane.world.locks.add("B0LOCKED01")
    # B0REWRITE2 は上限を超えた書き直し待ちが別の枠 (pool 無し) で残ったもの → 外す
    lane.picked["origins"] = [{"asin": A1, "pool": "ranking", "source_keyword": None},
                              {"asin": "B0REWRITE2", "pool": "", "source_keyword": None},
                              {"asin": "B0REWRITE1", "pool": "rewrite-queue", "source_keyword": None}]
    lane.sites["B0REWRITE1"] = 2
    w = Writer([wresult(article("B0REWRITE1"))])
    lane.run(w, "--max-articles", "1", "--max-rewrites", "2", "--dry-run")
    assert lane.seen["rewrite_cap"] == str(2 + wl.REWRITE_SPARES)
    assert "B0REWRITE1" not in lane.seen["existing"] and "B0DONE0001" in lane.seen["existing"]
    assert "B0LOCKED01" in lane.seen["existing"]
    assert [e["asin"] for e in events(lane, "write")] == ["B0REWRITE1"]
    # 上限に届かなくても、別の枠で残った書き直し待ちは書かない
    lane.run(Writer([wresult(article(A1))]), "--max-articles", "5", "--max-rewrites", "1", "--dry-run",
             clock=NOW + dt.timedelta(hours=1))
    assert "B0REWRITE2" not in [e["asin"] for e in events(lane, "write")]


def test_rewrites_off_by_default(lane):
    rq_dir = lane.repo / "data" / "rewrite_queue"
    rq_dir.mkdir(parents=True)
    (rq_dir / "B0REWRITE1.json").write_text(json.dumps(
        {"asin": "B0REWRITE1", "old_slug": "2026-06-01-B0REWRITE1", "requested_at": "2026-11-10T00:00:00Z"}))
    (lane.repo / "data" / "articles" / "2026-06-01-B0REWRITE1.json").write_text("{}")
    lane.run(Writer([wresult(article(A1))]), "--max-articles", "1", "--dry-run")
    assert lane.seen["rewrite_cap"] == "0" and "B0REWRITE1" in lane.seen["existing"]


# ---------------------------------------------------------------- 出典の状態 (候補供給 P1b)

def _status(lane):
    import source_status
    return source_status.load(lane.state / "source_status.json")


def test_status_skips_not_due_and_records_results(lane):
    import source_status
    lane.state.mkdir(parents=True, exist_ok=True)
    source_status.save(lane.state / "source_status.json", {
        A1: {"state": "insufficient", "checked_at": "2026-11-10", "checked_urls": [],
             "recheck_after": "2027-02-08"}})
    lane.sites[A3] = 1
    w = Writer([wresult(article(A2))])
    assert lane.run(w, "--max-articles", "2") == 0
    # 候補選びの除外に入る (キーワード枠・ランキング枠・first-party 枠で同じ判定)
    assert A1 in lane.seen["existing"]
    # 候補に来ても開かない
    assert [r["asin"] for r in events(lane, "skip_status")] == [A1]
    st = _status(lane)
    assert st[A2]["state"] == "written"  # 記事ができた (行を消すとリポジトリの写しで戻る)
    assert st[A3]["state"] == "insufficient" and st[A3]["sites"] == 1 and st[A3]["need"] == 2
    assert st[A1]["checked_at"] == "2026-11-10"  # 開いていないので変えない


def test_status_new_urls_trigger_recheck(lane, monkeypatch):
    import source_status
    lane.state.mkdir(parents=True, exist_ok=True)
    source_status.save(lane.state / "source_status.json", {
        A1: {"state": "insufficient", "checked_at": "2026-11-10", "checked_urls": ["https://old.example.jp/"],
             "recheck_after": "2027-02-08"}})
    monkeypatch.setattr(bjp, "source_candidates", lambda asin, no_web=False: {
        "mall": [], "third": [("https://new.example.jp/", "")], "prior": [], "dead": set(),
        "news": set(), "first_party": set(), "asin": asin})
    w = Writer([wresult(article(A1))])
    assert lane.run(w, "--max-articles", "1") == 0
    assert A1 not in lane.seen["existing"]
    assert events(lane, "pr")[0]["asin"] == A1


def test_second_stage_fills_with_rewrites(lane, monkeypatch):
    import article_pick
    calls = []

    def fake_pick(existing, seed):
        calls.append(__import__("os").environ.get("REWRITE_PICKS_PER_RUN"))
        if len(calls) == 1:
            return [{"asin": A1, "pool": "ranking", "source_keyword": None}]
        return [{"asin": A1, "pool": "ranking", "source_keyword": None},
                {"asin": "B0REWRITE1", "pool": "rewrite-queue", "source_keyword": None}]

    monkeypatch.setattr(article_pick, "pick_from_repo", fake_pick)
    lane.sites[A1] = 1  # 新規は出典不足
    w = Writer([wresult(article("B0REWRITE1"))])
    assert lane.run(w, "--max-articles", "2", "--max-rewrites", "1") == 0
    # 1 段目は枠 (1)、2 段目は残りの本数 (2)。どちらも出典不足の代わりの分を足して選ぶ
    assert calls == [str(1 + wl.REWRITE_SPARES), str(2 + wl.REWRITE_SPARES)]
    assert [r["asin"] for r in events(lane, "pr")] == ["B0REWRITE1"]
    assert ledger(lane)[-1]["second_stage"] == 1


def _rewrites(lane, n):
    asins = [f"B0REWRITE{i}" for i in range(1, n + 1)]
    lane.picked["origins"] = ([{"asin": a, "pool": "rewrite-queue", "source_keyword": None} for a in asins]
                              + [{"asin": A1, "pool": "ranking", "source_keyword": None}])
    return asins


def test_rewrite_slots_are_refilled_when_sources_are_short(lane):
    """出典不足の書き直しは枠に数えず、次の商品で埋める。埋まったら残りは開かない。"""
    r = _rewrites(lane, 6)
    lane.sites.update({r[0]: 0, r[1]: 0, r[3]: 0})
    w = Writer([wresult(article(a)) for a in (r[2], r[4], A1)])
    lane.run(w, "--max-articles", "3", "--max-rewrites", "2")
    assert [e["asin"] for e in events(lane, "pr")] == [r[2], r[4], A1]
    assert [e["asin"] for e in events(lane, "skip_sources")] == [r[0], r[1], r[3]]
    assert r[5] not in _status(lane)  # 枠が埋まった後の商品は見ていない
    assert _status(lane)[r[0]]["state"] == "article_short"


def test_failed_rewrite_uses_a_slot(lane):
    """書いて不合格だった書き直しは枠に数える (書き手の呼び出しを増やさない)。"""
    r = _rewrites(lane, 3)
    w = Writer([wresult(error="parse"), wresult(error="parse"), wresult(article(A1))])
    lane.run(w, "--max-articles", "1", "--max-rewrites", "1")
    assert [e["asin"] for e in events(lane, "failed")] == [r[0]]
    assert [e["asin"] for e in events(lane, "pr")] == [A1]


def test_only_the_first_rewrites_use_the_extra_search(lane, monkeypatch):
    """別の検索は枠の数の商品まで。予備で開く書き直しには使わない。"""
    r = _rewrites(lane, 4)
    lane.sites.update(dict.fromkeys(r, 0))
    got = {}

    def fake_extra(env, ledger, searcher, asin, checked, need, stats, **kw):
        got[asin] = searcher is not None
        return checked

    import extra_source_search
    monkeypatch.setattr(extra_source_search, "searcher_from_env",
                        lambda *a: SimpleNamespace(left=0, off={}, engines=lambda: []))
    monkeypatch.setattr(wl, "extra_search", fake_extra)
    lane.run(Writer([wresult(article(A1))]), "--max-articles", "1", "--max-rewrites", "2")
    assert got == {r[0]: True, r[1]: True, r[2]: False, r[3]: False, A1: True}


def test_spare_rewrites_do_not_shrink_the_backlog(lane, monkeypatch):
    _rewrites(lane, 6)
    caps = []
    monkeypatch.setattr(wl, "backlog_origins", lambda env, rows, origins, ex, cap, *a, **k: caps.append(cap) or [])
    lane.run(Writer([wresult(article("B0REWRITE1"))]), "--max-articles", "1", "--max-rewrites", "2",
             "--max-prechecks", "30", "--max-backlog", "30")
    assert caps[0] == 30 - (2 + 1) - 2 - wl.ARTICLE_RECHECKS  # 書き直しの枠 2 + 新記事の候補 1


def test_second_stage_stops_after_failed_rewrites(lane, monkeypatch):
    """2 段目も、落ちた書き直しを残りの本数に数える (予備まで書き手を呼び続けない)。"""
    import article_pick
    n = []

    def fake_pick(existing, seed):
        n.append(1)
        return [] if len(n) == 1 else [{"asin": f"B0REWRITE{i}", "pool": "rewrite-queue", "source_keyword": None}
                                       for i in range(1, 6)]

    monkeypatch.setattr(article_pick, "pick_from_repo", fake_pick)
    w = Writer([wresult(error="parse")] * 20)
    lane.run(w, "--max-articles", "2", "--max-rewrites", "1")
    assert len(events(lane, "failed")) == 2 and len(w.calls) == 4


def test_article_short_becomes_writable_article(lane):
    import source_status
    lane.state.mkdir(parents=True, exist_ok=True)
    source_status.save(lane.state / "source_status.json", {
        "B0ARTICLE1": {"state": "article_short", "checked_at": "2026-10-01", "checked_urls": [],
                       "recheck_after": "2026-10-31"},
        "B0ARTICLE2": {"state": "article_short", "checked_at": "2026-11-14", "checked_urls": [],
                       "recheck_after": "2026-12-14"}})
    lane.picked["origins"] = []
    lane.sites["B0ARTICLE1"] = 2
    assert lane.run(Writer([]), "--max-articles", "1") == 0
    st = _status(lane)
    assert st["B0ARTICLE1"]["state"] == "writable_article"
    assert st["B0ARTICLE2"]["state"] == "article_short"  # 期限前・候補が増えていない
    assert [r["asin"] for r in events(lane, "article_recheck")] == ["B0ARTICLE1"]


def test_dry_run_does_not_save_status(lane):
    lane.sites.update({A1: 1, A2: 1, A3: 1})
    assert lane.run(Writer([]), "--max-articles", "1", "--dry-run") == 0
    assert not (lane.state / "source_status.json").exists()


class StatusWorld(FakeWorld):
    def __init__(self, old_heads=()):
        super().__init__()
        self.old_heads = list(old_heads)

    def __call__(self, argv, input=None, **kw):
        if argv[:2] == ["git", "diff"]:
            self.calls.append((list(argv), input))
            return proc(1)  # 変更あり
        return super().__call__(argv, input, **kw)

    def gh(self, a, input_text):
        if a[:2] == ["pr", "list"] and "headRefName" in " ".join(a):
            return proc(0, json.dumps([{"number": 77, "headRefName": h} for h in self.old_heads]))
        if a[:2] == ["pr", "close"]:
            return proc(0)
        return super().gh(a, input_text)


def _facts_calls(lane):
    return [c for c, _ in lane.world.calls if "play_facts.py" in " ".join(c)]


def test_article_pr_carries_the_score_facts(lane):
    """navi-brain#293: 点に使う事実を、記事と同じコミットに入れる。"""
    assert lane.run(Writer([wresult(article(A1))]), "--max-articles", "1") == 0
    adds = [c for c, _ in lane.world.calls if c[:2] == ["git", "add"]]
    assert adds[0][3:] == [f"data/articles/{TODAY}-{A1}.json", f"data/raw/per_asin/{A1}/play_facts.json"]
    assert _facts_calls(lane)[0][-2:] == ["--asin", A1]


def test_article_pr_is_not_blocked_by_the_fact_reader(lane):
    """読めなかった回は記事だけで PR を出し、残りの記事では AI を呼ばない。"""
    lane.world.facts_rc = 1
    assert lane.run(Writer([wresult(article(A1)), wresult(article(A2))]), "--max-articles", "2") == 0
    assert len(events(lane, "pr")) == 2 and len(_facts_calls(lane)) == 1
    adds = [c for c, _ in lane.world.calls if c[:2] == ["git", "add"]]
    assert adds[0][3:] == [f"data/articles/{TODAY}-{A1}.json"]


def test_no_waiting_again_when_the_fact_reader_leaves_nothing(lane):
    """AI の答えが崩れて 1 件も残らなかったとき (終了コードは 0) も、次の記事では呼ばない。"""
    real = lane.world.__class__.__call__

    def nothing(argv, input=None, **kw):
        if "play_facts.py" in " ".join(argv):
            lane.world.calls.append((list(argv), input))
            return proc()
        return real(lane.world, argv, input, **kw)
    env = wl.Env(runner=nothing, python="py", clock=lambda: NOW)
    assert wl.read_play_facts(env, A1) == "" and wl.read_play_facts(env, A2) == ""
    assert len(_facts_calls(lane)) == 1


def test_score_evidence_touches_only_its_own_files(tmp_path, monkeypatch):
    """data/raw/per_asin にはほかの取得物もある。状態の PR に混ぜず、後片付けでも消さない。"""
    import subprocess

    def sh(*argv, **kw):
        return subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", **kw)
    monkeypatch.chdir(tmp_path)
    sh("git", "init", "-q")
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "maker_evidence.json").write_text("{}", encoding="utf-8")
    sh("git", "add", "."), sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x")
    new = tmp_path / "data" / "raw" / "per_asin" / "B0NEW00001"

    def runner(argv, input=None, timeout=None, **kw):
        if argv[0] == "git":
            return sh(*argv)
        if "play_facts.py" in argv[1]:
            new.mkdir(parents=True)
            (new / "play_facts.json").write_text("{}", encoding="utf-8")
            (new / "omcha_related.json").write_text("{}", encoding="utf-8")
        return proc()
    env = wl.Env(runner=runner, python="py", clock=lambda: NOW)
    paths = wl.score_evidence(env)
    assert paths == [wl.FACTS_GLOB]             # 変わっていない台帳は入れない
    assert wl.git(env, "add", "--", *paths).returncode == 0
    assert sh("git", "diff", "--cached", "--name-only").stdout.split() == ["data/raw/per_asin/B0NEW00001/play_facts.json"]
    sh("git", "reset", "-q")
    wl.git(env, "clean", "-fq", "--", wl.FACTS_GLOB)
    assert not (new / "play_facts.json").exists() and (new / "omcha_related.json").exists()


def test_publish_status_merges_marks_and_replaces_old_pr(tmp_path, monkeypatch):
    import source_status
    repo = tmp_path / "repo"
    (repo / "data" / "articles").mkdir(parents=True)
    (repo / "data" / "articles" / "2026-11-19-B0ARTICLE1.json").write_text(
        json.dumps({"title": "題", "product_name": "商品"}), encoding="utf-8")
    monkeypatch.chdir(repo)
    source_status.save(source_status.REPO_PATH, {
        "B0OLD00001": {"state": "insufficient", "checked_at": "2026-11-01"},
        "B0ARTICLE1": {"state": "article_short", "checked_at": "2026-11-01"}})
    world = StatusWorld(old_heads=["data/source-status-k8w-20261122-023000"])
    env = wl.Env(runner=world, python="py", clock=lambda: NOW)
    ours = {"B0ARTICLE1": {"state": "writable_article", "checked_at": "2026-11-15"},
            "B0NEW00001": {"state": "insufficient", "checked_at": "2026-11-15"}}
    url = wl.publish_status(env, "20261115-023000", tmp_path, ours)
    assert url.endswith("/pull/9001")
    merged = source_status.load(source_status.REPO_PATH)
    assert set(merged) == {"B0OLD00001", "B0ARTICLE1", "B0NEW00001"}
    assert merged["B0ARTICLE1"]["state"] == "writable_article"
    marker = json.loads((repo / "data" / "rewrite_queue" / "B0ARTICLE1.json").read_text(encoding="utf-8"))
    assert marker["old_slug"] == "2026-11-19-B0ARTICLE1"
    assert world.gh_cmds("pr", "close")[0][3] == "77"
    title = world.gh_cmds("pr", "create")[0]
    assert "k8-writer" not in " ".join(title)  # 記事 PR の見張りに拾わせない
    assert world.gh_cmds("pr", "merge")


def test_queued_rewrite_is_written_when_its_turn_comes(lane):
    """writable_article (記事の点検で届いて書き直しの待ちに入れた) は、候補に来たら書く。"""
    import source_status
    lane.state.mkdir(parents=True, exist_ok=True)
    source_status.save(lane.state / "source_status.json", {
        A1: {"state": "writable_article", "checked_at": "2026-11-14", "checked_urls": []}})
    w = Writer([wresult(article(A1))])
    assert lane.run(w, "--max-articles", "1") == 0
    assert events(lane, "pr")[0]["asin"] == A1
    assert _status(lane)[A1]["state"] == "written"


def test_written_is_not_revived_by_repo_copy(lane):
    """記事を書いた商品の状態が、リポジトリの写し (古い insufficient) との合わせで戻らない。"""
    import source_status
    (lane.repo / "data").mkdir(exist_ok=True)
    source_status.save(lane.repo / source_status.REPO_PATH, {
        A1: {"state": "writable_article", "checked_at": "2026-11-10", "checked_urls": []}})
    w = Writer([wresult(article(A1))])
    assert lane.run(w, "--max-articles", "1") == 0
    st = source_status.merge(source_status.load(lane.repo / source_status.REPO_PATH), _status(lane))
    assert st[A1]["state"] == "written"


def test_forced_asin_is_not_skipped_by_status(lane):
    import source_status
    lane.state.mkdir(parents=True, exist_ok=True)
    source_status.save(lane.state / "source_status.json", {
        A1: {"state": "insufficient", "checked_at": "2026-11-10", "checked_urls": [],
             "recheck_after": "2027-02-08"}})
    w = Writer([wresult(article(A1))])
    assert lane.run(w, "--max-articles", "1", "--asin", A1) == 0
    assert not events(lane, "skip_status") and events(lane, "pr")[0]["asin"] == A1


def test_rewrite_candidate_short_becomes_article_short(lane):
    lane.picked["origins"] = [{"asin": "B0REWRITE1", "pool": "rewrite-queue", "source_keyword": None}]
    lane.sites["B0REWRITE1"] = 0  # B0R… は新発売の扱い (要るのは 1 サイト)
    assert lane.run(Writer([]), "--max-articles", "1") == 0
    assert _status(lane)["B0REWRITE1"]["state"] == "article_short"


# ---- 書き直し待ちの article_short を候補選びの前に外す (navi-brain#211, 2026-12-02) ----

def test_not_due_asins_includes_article_short():
    today = dt.date(2026, 12, 2)
    status = {
        # 記事の点検で出典が足りなかった書き直し待ち: 期限まで外す (以前は残って空振りした)
        "B0SHORT001": {"state": "article_short", "recheck_after": "2026-12-28", "checked_urls": ["u1"]},
        "B0INSUF001": {"state": "insufficient", "recheck_after": "2027-02-01", "checked_urls": ["u1"]},
        "B0NEW00001": {"state": "waiting_new", "recheck_after": "2026-12-20", "checked_urls": ["u1"]},
        # 書ける・書き直し待ちに入った・期限が来た・新しい URL がある: 外さない
        "B0WRITE001": {"state": "writable"},
        "B0WART0001": {"state": "writable_article"},
        "B0DUE00001": {"state": "article_short", "recheck_after": "2026-12-01", "checked_urls": ["u1"]},
        "B0NEWURL01": {"state": "article_short", "recheck_after": "2026-12-28", "checked_urls": ["u1"]},
    }
    urls = {"B0NEWURL01": ["u1", "u2"]}
    out = wl.not_due_asins(status, today, candidates_of=lambda a: urls.get(a, ["u1"]))
    assert out == {"B0SHORT001", "B0INSUF001", "B0NEW00001"}


def test_not_due_asins_matches_due_for_every_wait_state():
    import source_status
    today = dt.date(2026, 12, 2)
    for state in source_status.WAIT_STATES:
        e = {"state": state, "recheck_after": "2026-12-28", "checked_urls": ["u1"]}
        assert source_status.due(e, ["u1"], today)[0] is False
        assert wl.not_due_asins({"B0X": e}, today, candidates_of=lambda a: ["u1"]) == {"B0X"}


def test_article_short_rewrite_is_excluded_before_pick_but_writable_one_is_not(lane):
    """書き直し待ちのうち、期限前の article_short は候補選びの前に外す。書ける方は外さない (agy 指摘)。"""
    import source_status
    rq_dir = lane.repo / "data" / "rewrite_queue"
    rq_dir.mkdir(parents=True)
    for asin in ("B0SHORT001", "B0WART0001", "B0DUE00001"):
        (rq_dir / "{}.json".format(asin)).write_text(json.dumps(
            {"asin": asin, "old_slug": "2026-06-01-" + asin, "requested_at": "2026-11-10T00:00:00Z"}))
        (lane.repo / "data" / "articles" / "2026-06-01-{}.json".format(asin)).write_text("{}")
    lane.state.mkdir(parents=True, exist_ok=True)
    now = dt.datetime(2026, 12, 2, 18, 0, tzinfo=dt.timezone.utc)  # JST 12-03
    today = dt.date(2026, 12, 3)
    source_status.save(lane.state / "source_status.json", {
        "B0SHORT001": {"state": "article_short", "checked_at": "2026-11-28", "checked_urls": [],
                       "recheck_after": (today + dt.timedelta(days=20)).isoformat()},
        "B0WART0001": {"state": "writable_article", "checked_at": "2026-11-28", "checked_urls": []},
        # 期限が今日: 見直すので外さない
        "B0DUE00001": {"state": "article_short", "checked_at": "2026-11-01", "checked_urls": [],
                       "recheck_after": today.isoformat()},
    })
    lane.run(Writer([wresult(article(A1))]), "--max-articles", "1", "--max-rewrites", "3", "--dry-run",
             clock=lambda: now)
    assert "B0SHORT001" in lane.seen["existing"]
    assert "B0WART0001" not in lane.seen["existing"] and "B0DUE00001" not in lane.seen["existing"]


def _day_rows(day, limit, prs, quota=False, gate=None):
    rows = [{"event": "run_start", "jst_date": day, "max_articles": limit}]
    rows += [{"event": "pr", "jst_date": day, "asin": f"B0P{day[-2:]}{i:05d}"} for i in range(prs)]
    if quota:
        rows.append({"event": "quota", "jst_date": day})
    if gate:
        rows.append({"event": "gate", "jst_date": day, "reason": gate})
    return rows


def test_weekly_rule_verdicts():
    # NOW は 2026-11-15 02:30 JST。直近 7 日 = 11-09〜11-15
    days = [f"2026-11-{d:02d}" for d in range(9, 16)]
    low = [r for d in days for r in _day_rows(d, 15, 3)]
    assert wl.weekly_rule(low, NOW) == (0, 0, "据え置き")
    # 上限に届いた日が 3 日 (PR 数か、上限で書かずに終えた回)
    cap = low + [r for d in days[:2] for r in _day_rows(d, 15, 15)] + _day_rows(days[3], 15, 0, gate="daily articles 15 >= 15")
    assert wl.weekly_rule(cap, NOW)[1:] == (3, "記事の上限を上げる")
    # 枠切れが 1 日あれば上げない
    assert wl.weekly_rule(cap + _day_rows(days[4], 15, 0, quota=True), NOW) == (1, 3, "据え置き")
    # 枠切れ 2 日 (1 日は Claude 側) で下げる。窓の外の日は数えない
    q = low + _day_rows(days[5], 15, 0, gate="agy MCP recorded quota for x until y")
    got = wl.weekly_rule(q, NOW, other_quota_days={days[6], "2026-11-01"})
    assert got[0] == 2 and got[2].startswith("記事の上限を下げる")
    # 試運転の回は上限に数えない
    dry = [{"event": "run_start", "jst_date": days[0], "max_articles": 1, "dry_run": True, "run_id": "d"},
           {"event": "pr", "jst_date": days[0], "run_id": "d"},
           {"event": "gate", "jst_date": days[1], "run_id": "d2", "reason": "daily articles 1 >= 1"},
           {"event": "run_start", "jst_date": days[1], "max_articles": 1, "dry_run": True, "run_id": "d2"},
           {"event": "quota", "jst_date": days[2], "run_id": "d3"},
           {"event": "run_start", "jst_date": days[2], "dry_run": True, "run_id": "d3"}]
    assert wl.weekly_rule(dry, NOW) == (0, 0, "据え置き")


def test_mcp_quota_days(tmp_path):
    p = tmp_path / "usage.jsonl"
    p.write_text("\n".join([
        json.dumps({"ts": "2026-11-23T10:00:00", "ok": False, "error": "agy の枠切れ (RESOURCE_EXHAUSTED)"}),
        json.dumps({"ts": "2026-11-24T10:00:00", "ok": True, "error": None, "fell_back_from": "argon"}),
        json.dumps({"ts": "2026-11-25T10:00:00", "ok": False, "error": "timeout"}),
        json.dumps({"ts": "2026-11-26T10:00:00", "ok": False, "error": "quota", "model": "claude-sonnet-5-5-medium",
                    "engine": "claude"}),
        json.dumps({"ts": "2026-11-27T10:00:00", "ok": False, "error": "quota", "model": "gemini-4-hydrogen-high",
                    "engine": "agy"}),
        "not json", "[1, 2]", "42"]), encoding="utf-8")
    with open(p, "ab") as f:
        f.write(b"\n\xff\xfe broken utf-8\n")
    # 26 日は agy の中の Claude の枠切れ（書き手の Gemini の枠ではない）なので数えない
    assert wl.mcp_quota_days(p) == {"2026-11-23", "2026-11-27"}
    assert wl.mcp_quota_days(tmp_path / "missing.jsonl") == set()


def test_report_has_weekly_rule(lane):
    lane.run(Writer([wresult(article(A1))]), "--max-articles", "1")
    report = wl.build_report(ledger(lane), {}, NOW + dt.timedelta(hours=1), other_quota_days={"2026-11-14"})
    assert "週の基準" in report and "枠切れの日 1" in report and "上限に届いた日 1" in report


# ---------------------------------------------------------------- 体験談素材 (#4841)

def _write_experience(lane, asin, generated_at="2026-11-14T20:00:00Z"):
    d = lane.repo / "data" / "raw" / "per_asin" / asin
    d.mkdir(parents=True, exist_ok=True)
    (d / "experience.json").write_text(json.dumps(
        {"generated_at": generated_at, "snippets": [{"text": "x", "aspect": "体験談"}]}), encoding="utf-8")


def _prompt_with_experience(monkeypatch):
    def build(asin, **kw):
        base = (f"PROMPT {asin} https://www.amazon.co.jp/dp/{asin}/ {CITABLE[0]} {CITABLE[1]} "
                f"https://m.media-amazon.com/images/I/x.jpg")
        if Path("data/raw/per_asin", asin, "experience.json").exists():
            base += "\n" + wl.EXPERIENCE_MARK + "\n{}"
        return base
    monkeypatch.setattr(bjp, "build_prompt", build)


def _origin_rows(lane):
    p = lane.state / "origin_input.jsonl"
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []


def test_material_wait_alternates_and_marks_status(lane):
    """書く・見送るを交互に (見送りはその回に書いた本数未満)。先頭は必ず書く。"""
    w = Writer([wresult(article(A1)), wresult(article(A3))])
    assert lane.run(w, "--max-articles", "3", "--material-wait-days", "2") == 0
    assert [r["asin"] for r in events(lane, "pr")] == [A1, A3]
    assert [r["asin"] for r in events(lane, "material_wait")] == [A2]
    st = _status(lane)
    assert st[A2]["state"] == "writable"
    assert st[A2]["material_requested"] == TODAY and st[A2]["material_wait_until"] == "2026-11-17"
    assert st[A2]["material_pool"] == "keyword" and st[A2]["material_source_keyword"] == "kw"


def test_material_wait_respects_per_run_max(lane):
    A4 = "B0DDDDDDD4"
    lane.picked["origins"].append({"asin": A4, "pool": "ranking", "source_keyword": None})
    w = Writer([wresult(article(A1)), wresult(article(A3)), wresult(article(A4))])
    assert lane.run(w, "--max-articles", "4", "--material-wait-days", "2",
                    "--material-wait-max", "1") == 0
    # 交互なら A4 も見送れるが、上限 1 で書く
    assert [r["asin"] for r in events(lane, "material_wait")] == [A2]
    assert [r["asin"] for r in events(lane, "pr")] == [A1, A3, A4]


def test_material_wait_never_defers_first_candidate(lane):
    """出典を通る商品が 1 件しか無い日でも、記事 PR は出る (63 の見張りを赤くしない)。"""
    lane.picked["origins"] = [{"asin": A1, "pool": "ranking", "source_keyword": None}]
    w = Writer([wresult(article(A1))])
    assert lane.run(w, "--max-articles", "3", "--material-wait-days", "2") == 0
    assert events(lane, "material_wait") == [] and [r["asin"] for r in events(lane, "pr")] == [A1]


def test_material_wait_skips_new_products(lane, monkeypatch):
    monkeypatch.setattr(wl, "required_non_sales_sites", lambda asin: 1)
    w = Writer([wresult(article(A1))])
    assert lane.run(w, "--max-articles", "1", "--material-wait-days", "2") == 0
    assert events(lane, "material_wait") == [] and [r["asin"] for r in events(lane, "pr")] == [A1]


def test_material_present_is_written_and_recorded(lane, monkeypatch):
    _prompt_with_experience(monkeypatch)
    _write_experience(lane, A1)
    w = Writer([wresult(article(A1))])
    assert lane.run(w, "--max-articles", "1", "--material-wait-days", "2") == 0
    pr = events(lane, "pr")
    assert [r["asin"] for r in pr] == [A1]
    assert pr[0]["experience_in_prompt"] is True and pr[0]["experience_generated_at"] == "2026-11-14T20:00:00Z"
    rows = _origin_rows(lane)
    assert rows[0]["asin"] == A1 and rows[0]["experience_in_prompt"] is True


def test_written_without_material_records_false(lane):
    w = Writer([wresult(article(A1))])
    assert lane.run(w, "--max-articles", "1") == 0  # 待ち無し (fixture の既定)
    rows = _origin_rows(lane)
    assert rows[0]["experience_in_prompt"] is False and rows[0]["experience_generated_at"] is None


def test_material_waiting_is_skipped_without_precheck(lane):
    import source_status
    lane.state.mkdir(parents=True, exist_ok=True)
    source_status.save(lane.state / "source_status.json", {
        A1: {"state": "writable", "checked_at": "2026-11-14", "checked_urls": [],
             "material_requested": "2026-11-14", "material_wait_until": "2026-11-16",
             "material_pool": "ranking"}})
    lane.picked["origins"] = [{"asin": A1, "pool": "ranking", "source_keyword": None}]
    w = Writer([])
    assert lane.run(w, "--max-articles", "1", "--material-wait-days", "2") == 0
    assert [r["asin"] for r in events(lane, "skip_material_wait")] == [A1]
    assert _status(lane)[A1]["checked_at"] == "2026-11-14"  # 開いていない


def test_material_arrived_while_waiting_is_written(lane, monkeypatch):
    import source_status
    _prompt_with_experience(monkeypatch)
    _write_experience(lane, A1)
    lane.state.mkdir(parents=True, exist_ok=True)
    source_status.save(lane.state / "source_status.json", {
        A1: {"state": "writable", "checked_at": "2026-11-14", "checked_urls": [],
             "material_requested": "2026-11-14", "material_wait_until": "2026-11-16"}})
    lane.picked["origins"] = [{"asin": A1, "pool": "ranking", "source_keyword": None}]
    w = Writer([wresult(article(A1))])
    assert lane.run(w, "--max-articles", "1", "--material-wait-days", "2") == 0
    assert [r["asin"] for r in events(lane, "pr")] == [A1]
    assert events(lane, "pr")[0]["experience_in_prompt"] is True


def test_material_ready_returns_to_front_and_is_written_once_waited(lane):
    import source_status
    d = lane.repo / "data" / "raw" / "per_asin" / A3
    d.mkdir(parents=True, exist_ok=True)
    (d / "amazon.json").write_text("{}", encoding="utf-8")
    lane.state.mkdir(parents=True, exist_ok=True)
    source_status.save(lane.state / "source_status.json", {
        A3: {"state": "writable", "checked_at": "2026-11-13", "checked_urls": [],
             "material_requested": "2026-11-13", "material_wait_until": "2026-11-15",
             "material_pool": "supply-random", "material_source_keyword": "kw3"}})
    lane.picked["origins"] = [{"asin": A2, "pool": "keyword", "source_keyword": "kw"}]
    w = Writer([wresult(article(A3))])
    # 素材は届かなかったが、待ちは 1 回だけ。先頭に戻って素材無しで書く (見送りの上限 0 でも同じ)
    assert lane.run(w, "--max-articles", "1", "--material-wait-days", "2") == 0
    assert [r["asin"] for r in events(lane, "pr")] == [A3]
    rows = _origin_rows(lane)
    assert rows[0]["asin"] == A3 and rows[0]["pool"] == "supply-random"
    assert rows[0]["source_keyword"] == "kw3" and rows[0]["experience_in_prompt"] is False
    assert _status(lane)[A3]["state"] == "written"


def test_material_marks_are_cleared_when_writing_fails(lane):
    """待ちは 1 回だけ。書きに行ったら印を外す (書き損じても翌日また先頭に戻らない)。"""
    import source_status
    lane.state.mkdir(parents=True, exist_ok=True)
    source_status.save(lane.state / "source_status.json", {
        A1: {"state": "writable", "checked_at": "2026-11-13", "checked_urls": [],
             "material_requested": "2026-11-13", "material_wait_until": "2026-11-15",
             "material_pool": "ranking"}})
    lane.picked["origins"] = [{"asin": A1, "pool": "ranking", "source_keyword": None}]
    w = Writer([wresult(article(A2)), wresult(article(A2))])  # 別の商品の記事 = 不合格
    assert lane.run(w, "--max-articles", "1", "--material-wait-days", "2") == 0
    assert [r["asin"] for r in events(lane, "failed")] == [A1]
    st = _status(lane)[A1]
    assert not any(k in st for k in source_status.MATERIAL_KEYS)
    assert source_status.material_ready(_status(lane), dt.date(2026, 11, 16)) == []


def test_material_origins_skips_busy_and_keeps_existing_origin():
    import source_status  # noqa: F401
    today = dt.date(2026, 11, 15)
    status = {A1: {"material_requested": "2026-11-13", "material_wait_until": "2026-11-15",
                   "state": "writable", "material_pool": "ranking"},
              A2: {"material_requested": "2026-11-13", "material_wait_until": "2026-11-14",
                   "state": "writable", "material_pool": "keyword"},
              A3: {"material_requested": "2026-11-15", "material_wait_until": "2026-11-17",
                   "state": "writable"}}
    origins = [{"asin": "B0DDDDDDD4", "pool": "ranking"}, {"asin": A1, "pool": "cluster", "cluster": "c"}]
    out = wl.material_origins(status, today, origins, busy={A2})
    # A2 は busy (記事あり等)・A3 はまだ待ち。A1 は元の候補 (cluster) のまま先頭へ
    assert [o["asin"] for o in out] == [A1, "B0DDDDDDD4"] and out[0]["pool"] == "cluster"


def test_material_origins_drops_same_product_of_article_or_candidate(tmp_path):
    """待っている間に別の色の記事ができた商品は戻さない (判定は戻すときにも通す)。"""
    today = dt.date(2026, 11, 15)
    entry = {"material_requested": "2026-11-13", "material_wait_until": "2026-11-14", "state": "writable"}
    status = {A1: dict(entry), A2: dict(entry), A3: dict(entry)}
    for a in (A1, A2, A3):
        (tmp_path / a).mkdir()
        (tmp_path / a / "amazon.json").write_text("{}", encoding="utf-8")
    origin = {"asin": "B0DDDDDDD4", "pool": "ranking"}
    claimed = []

    def checker():
        def same(asin):  # A1 = 既存記事の色違い、A3 = A2 (この回で戻す) の色違い
            return "X" if asin == A1 or (asin == A3 and A2 in claimed) else None
        same.claim = claimed.append
        return same

    out = wl.material_origins(status, today, [origin], busy=set(), per_dir=str(tmp_path), checker=checker)
    assert [o["asin"] for o in out] == [A2, "B0DDDDDDD4"]
    assert claimed == ["B0DDDDDDD4", A2]
    # 判定を作れないときは外さない
    out = wl.material_origins(status, today, [origin], busy=set(), per_dir=str(tmp_path), checker=lambda: None)
    assert [o["asin"] for o in out] == [A1, A2, A3, "B0DDDDDDD4"]


def _fetch_env(results):
    calls = []

    def runner(argv, **kw):
        calls.append(argv)
        return results[min(len(calls), len(results)) - 1]
    return wl.Env(runner=runner), calls


def test_fetch_main_retries_after_lost_ref_race(monkeypatch):
    """同じクローンを使う別のレーンと fetch がぶつかって負けても、やり直して続ける (amazon-home-ops#361)。"""
    waits = []
    monkeypatch.setattr(wl.time, "sleep", waits.append)
    lost = proc(1, "", "error: cannot lock ref 'refs/remotes/origin/main': is at b but expected a")
    env, calls = _fetch_env([lost, proc()])
    wl.fetch_main(env)
    assert calls == [["git", "fetch", "origin", "main"]] * 2 and waits == [5]


def test_fetch_main_gives_up_with_reason(monkeypatch):
    waits = []
    monkeypatch.setattr(wl.time, "sleep", waits.append)
    env, calls = _fetch_env([proc(128, "", "fatal: could not read Username")])
    with pytest.raises(RuntimeError, match="could not read Username"):
        wl.fetch_main(env)
    assert len(calls) == 4 and waits == [5, 10, 15]


# ---------------------------------------------------------------- Muse の購入者の声 (navi-brain#185 U3)

def _write_voices(lane, asin, show_until="2027-05-15", where="per_asin"):
    d = {"asin": asin, "collected_on": "2026-11-14", "show_until": show_until, "origin": "MUSE-300",
         "subject": "", "scope": "Instagram の投稿", "excluded_promotions": 0, "searched_posts": 12,
         "good": [{"text": "親子で長く遊べるという声", "count": 3, "where": "Instagram"}],
         "concerns": [], "age": []}
    if where == "per_asin":
        p = lane.repo / "data" / "raw" / "per_asin" / asin / "muse_voices.json"
    else:
        p = lane.repo / "hugo" / "data" / "voices" / f"{asin}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")


def _prompt_with_voices(monkeypatch):
    def build(asin, **kw):
        base = (f"PROMPT {asin} https://www.amazon.co.jp/dp/{asin}/ {CITABLE[0]} {CITABLE[1]} "
                f"https://m.media-amazon.com/images/I/x.jpg")
        if bjp.voices_material(asin, today=kw.get("today")):
            base += "\n" + bjp.VOICES_MARK + "\n{}"
        return base
    monkeypatch.setattr(bjp, "build_prompt", build)


def test_voices_count_as_material_and_are_recorded(lane, monkeypatch):
    """Muse の声がある商品は素材待ちにしない。渡したことを台帳に残す。"""
    _prompt_with_voices(monkeypatch)
    _write_voices(lane, A2)
    w = Writer([wresult(article(A1)), wresult(article(A2)), wresult(article(A3))])
    assert lane.run(w, "--max-articles", "3", "--material-wait-days", "2") == 0
    # A2 は声があるので待たずに書く。待ちに回るのは素材の無い A3
    assert [r["asin"] for r in events(lane, "material_wait")] == [A3]
    assert [r["asin"] for r in events(lane, "pr")] == [A1, A2]
    pr = {r["asin"]: r for r in events(lane, "pr")}
    assert pr[A2]["voices_in_prompt"] is True and pr[A1]["voices_in_prompt"] is False
    rows = {r["asin"]: r for r in _origin_rows(lane)}
    assert rows[A2]["voices_in_prompt"] is True and rows[A1]["voices_in_prompt"] is False


def test_voices_arrived_while_waiting_is_written(lane, monkeypatch):
    import source_status
    _prompt_with_voices(monkeypatch)
    _write_voices(lane, A1, where="hugo")
    lane.state.mkdir(parents=True, exist_ok=True)
    source_status.save(lane.state / "source_status.json", {
        A1: {"state": "writable", "checked_at": "2026-11-14", "checked_urls": [],
             "material_requested": "2026-11-14", "material_wait_until": "2026-11-16"}})
    lane.picked["origins"] = [{"asin": A1, "pool": "ranking", "source_keyword": None}]
    w = Writer([wresult(article(A1))])
    assert lane.run(w, "--max-articles", "1", "--material-wait-days", "2") == 0
    assert events(lane, "skip_material_wait") == []
    assert [r["asin"] for r in events(lane, "pr")] == [A1]
    assert events(lane, "pr")[0]["voices_in_prompt"] is True


def test_expired_voices_are_not_material(lane):
    _write_voices(lane, A1, show_until="2026-11-01")
    assert wl.has_writer_material(A1, today=TODAY) is False
    _write_voices(lane, A1)
    assert wl.has_writer_material(A1, today=TODAY) is True


# ---------------------------------------------------------------- 素材が届いた商品を同じ日に書く (navi-brain#287)

def _wait_row(requested=TODAY, until="2026-11-17", **kw):
    return dict({"state": "writable", "checked_at": requested, "checked_urls": [],
                 "material_requested": requested, "material_wait_until": until,
                 "material_pool": "sourced-backlog"}, **kw)


def _save_status(lane, rows):
    import source_status
    lane.state.mkdir(parents=True, exist_ok=True)
    source_status.save(lane.state / "source_status.json", rows)
    for asin in rows:
        d = lane.repo / "data" / "raw" / "per_asin" / asin
        d.mkdir(parents=True, exist_ok=True)
        (d / "amazon.json").write_text("{}", encoding="utf-8")


def test_hold_leaves_room_for_items_deferred_today(lane):
    """見送った 1 件の枠を空けて終える (上限 2: 1 本書く・1 件見送る・3 件目は書かない)。"""
    w = Writer([wresult(article(A1))])
    assert lane.run(w, "--max-articles", "2", "--material-wait-days", "2", "--hold-for-material", "5") == 0
    assert [r["asin"] for r in events(lane, "pr")] == [A1]
    assert [r["asin"] for r in events(lane, "material_wait")] == [A2]


def test_arrived_only_writes_just_the_arrived_item_in_the_held_slot(lane, monkeypatch):
    _prompt_with_experience(monkeypatch)
    _save_status(lane, {A1: _wait_row(), A2: _wait_row(),
                        # 待ちが明けただけの商品は、届いた商品だけの回では書かない
                        A3: _wait_row("2026-11-12", "2026-11-14")})
    _write_experience(lane, A2)
    w = Writer([wresult(article(A2))])
    # 上限 1・A1 のために 1 枠空いていても、届いた A2 はその枠で書く
    assert lane.run(w, "--max-articles", "1", "--material-wait-days", "2", "--hold-for-material", "5",
                    "--arrived-only") == 0
    assert [r["asin"] for r in events(lane, "pr")] == [A2]
    assert "existing" not in lane.seen  # 候補は選んでいない
    assert events(lane, "listing_review") == [] and events(lane, "private_analytics") == []


def test_arrived_item_comes_before_ordinary_candidates(lane, monkeypatch):
    _prompt_with_experience(monkeypatch)
    _save_status(lane, {A3: _wait_row("2026-11-14", "2026-11-16")})
    _write_experience(lane, A3)
    lane.picked["origins"] = [{"asin": A1, "pool": "ranking", "source_keyword": None}]
    assert lane.run(Writer([wresult(article(A3))]), "--max-articles", "1", "--material-wait-days", "2") == 0
    assert [r["asin"] for r in events(lane, "pr")] == [A3]


def test_arrived_item_that_cannot_be_written_is_marked_once(lane, monkeypatch):
    """別の PR が開いている商品は書かない。印が残り、due はもう起こさない。"""
    _save_status(lane, {A2: _wait_row()})
    _write_experience(lane, A2)
    lane.world.open_titles = [f"[k8-writer] 記事生成: {A2}"]
    assert lane.run(Writer([]), "--max-articles", "3", "--arrived-only") == 0
    assert [r["asin"] for r in events(lane, "arrived_skip")] == [A2]
    assert wl.arrived_tried(ledger(lane), TODAY) == {A2}


def test_new_product_from_stock_waits_but_ranking_does_not(lane, monkeypatch):
    monkeypatch.setattr(wl, "required_non_sales_sites", lambda asin: 1)
    lane.picked["origins"] = [{"asin": A1, "pool": "ranking", "source_keyword": None},
                              {"asin": A2, "pool": "ranking", "source_keyword": None},
                              {"asin": A3, "pool": "sourced-backlog", "source_keyword": None}]
    w = Writer([wresult(article(A1)), wresult(article(A2))])
    assert lane.run(w, "--max-articles", "3", "--material-wait-days", "2") == 0
    assert [r["asin"] for r in events(lane, "pr")] == [A1, A2]
    assert [r["asin"] for r in events(lane, "material_wait")] == [A3]


def _jst(h, m, day=15):
    return dt.datetime(2026, 11, day, h, m, tzinfo=wl.JST)


def _start(t, **kw):
    return dict({"event": "run_start", "ts": wl.iso(t), "jst_date": wl.jst_day(t)}, **kw)


def test_due_kind_slots(lane):
    d = lambda rows, t: wl.due_kind(rows, {}, t, 10, 20)[0]  # noqa: E731
    first = _start(_jst(2, 30))
    assert d([], _jst(2, 30)) == wl.DUE_FULL_HOLD
    assert d([first], _jst(3, 0)) == wl.DUE_NOTHING
    assert d([first], _jst(10, 30)) == wl.DUE_FULL
    assert d([first, _start(_jst(10, 30))], _jst(23, 30)) == wl.DUE_NOTHING
    # 日付が変わっても、前の日の昼の回が済んでいれば 02:30 まで始めない
    assert d([first, _start(_jst(10, 30))], _jst(1, 0, day=16)) == wl.DUE_NOTHING
    # 予定の回を逃したら、起きた後に始める
    assert d([], _jst(9, 0)) == wl.DUE_FULL_HOLD
    # 届いた商品だけの回・試運転・商品を指定した回は、全部の回に数えない
    for kw in ({"arrived_only": True}, {"dry_run": True}, {"forced": True}):
        assert d([_start(_jst(2, 40), **kw)], _jst(3, 0)) == wl.DUE_FULL_HOLD


def test_due_kind_arrived(lane):
    status = {A1: _wait_row(), A2: _wait_row()}
    rows = [_start(_jst(2, 30)), {"event": "material_wait", "asin": A1, "jst_date": TODAY}]
    now = _jst(5, 0)
    assert wl.due_kind(rows, status, now, 10, 20)[0] == wl.DUE_NOTHING
    _write_experience(lane, A1)
    assert wl.due_kind(rows, status, now, 10, 20) == (wl.DUE_ARRIVED, f"arrived {A1}")
    # 今日もう試した・その日の本数か呼び出しが上限なら起こさない
    assert wl.due_kind(rows + [{"event": "failed", "asin": A1, "jst_date": TODAY}], status, now, 10, 20)[0] \
        == wl.DUE_NOTHING
    prs = [{"event": "pr", "asin": "B0X", "jst_date": TODAY}] * 10
    assert wl.due_kind(rows + prs, status, now, 10, 20)[0] == wl.DUE_NOTHING
    assert wl.due_kind(rows + [{"event": "write", "jst_date": TODAY}] * 20, status, now, 10, 20)[0] == wl.DUE_NOTHING


def test_due_command_uses_ledger_and_quota(lane, monkeypatch, capsys):
    _save_status(lane, {A1: _wait_row()})
    _write_experience(lane, A1)
    env = wl.Env(runner=lane.world, writer=Writer([]), python="py", clock=lambda: NOW + dt.timedelta(hours=2))
    args = SimpleNamespace(state_dir=str(lane.state), max_articles=10, max_calls=20, max_tokens=wl.MAX_TOKENS,
                           model=wl.DEFAULT_MODEL)
    assert wl.cmd_due(args, env) == wl.DUE_FULL_HOLD
    (lane.state / "ledger.jsonl").write_text(json.dumps(_start(NOW)) + "\n", encoding="utf-8")
    assert wl.cmd_due(args, env) == wl.DUE_ARRIVED
    monkeypatch.setattr(wl, "quota_gate", lambda *a, **k: "wait")
    assert wl.cmd_due(args, env) == wl.DUE_NOTHING


def test_due_stops_at_daily_tokens(lane):
    _write_experience(lane, A1)
    rows = [_start(_jst(2, 30)), {"event": "write", "jst_date": TODAY, "tokens": wl.MAX_TOKENS}]
    assert wl.due_kind(rows, {A1: _wait_row()}, _jst(5, 0), 10, 20)[0] == wl.DUE_NOTHING


def test_arrived_item_is_retried_when_github_fails(lane, monkeypatch):
    _save_status(lane, {A2: _wait_row()})
    _write_experience(lane, A2)

    def boom(env):
        raise RuntimeError("gh pr list failed")
    monkeypatch.setattr(wl, "open_pr_asins", boom)
    lane.run(Writer([]), "--max-articles", "3", "--arrived-only")
    assert events(lane, "arrived_skip") == [] and wl.arrived_tried(ledger(lane), TODAY) == set()


def test_crash_records_the_item_so_due_does_not_loop(lane, monkeypatch):
    _save_status(lane, {A2: _wait_row()})
    _write_experience(lane, A2)

    def boom(*a, **k):
        raise ValueError("bad page")
    monkeypatch.setattr(wl, "precheck", boom)
    assert lane.run(Writer([]), "--max-articles", "3", "--arrived-only") == 1
    assert wl.arrived_tried(ledger(lane), TODAY) == {A2}


def test_photos_are_passed_to_writer_and_recorded(lane, monkeypatch):
    """navi-brain#287: 写真は書き直しにも渡す (渡さないと写真由来の事実を消してしまう)。"""
    got = []

    def writer(prompt, **kw):
        got.append(kw.get("images"))
        # 1 回目は対象と違う商品の記事を返して不合格にし、書き直しに進ませる
        return wresult(article(A2 if len(got) == 1 else A1))

    monkeypatch.setattr(wl.Env, "photos", lambda self, asin, dest, limit: [Path(dest) / "photo1.jpg"][:limit])
    assert lane.run(writer, "--max-articles", "1") == 0
    assert len(got) == 2 and all(len(g) == 1 and g[0].endswith("photo1.jpg") for g in got)
    assert [e["photos"] for e in events(lane, "write")] == [1, 1]


@pytest.mark.parametrize("extra", [("--max-photos", "0"), ("--backend", "ollama")])
def test_max_photos_zero_and_ollama_do_not_fetch(lane, monkeypatch, extra):
    def boom(*a, **k):
        raise AssertionError("should not fetch photos")

    monkeypatch.setattr(wl.Env, "photos", boom)
    assert lane.run(Writer([wresult(article(A1))]), "--max-articles", "1", *extra) == 0
    assert events(lane, "write")[0]["photos"] == 0


# ---------------------------------------------------------------- 在庫の素材を先に頼む (navi-brain#287)

def _stock(monkeypatch, asins):
    """在庫の候補を固定する (sourced_backlog の並びはそのテストで見る)。外すものは本物の判定に従う。"""
    import sourced_backlog

    def fake(exclude, cap, ready=(), **kw):
        return sorted((a for a in asins if a not in exclude), key=lambda a: a not in set(ready))[:cap]
    monkeypatch.setattr(sourced_backlog, "candidates", fake)


def _run_ahead(lane, w, *extra):
    lane.picked["origins"] = [{"asin": A1, "pool": "ranking", "source_keyword": None}]
    return lane.run(w, "--max-articles", "1", "--stock-ahead", "2", *extra)


def test_stock_ahead_asks_for_material_without_writing(lane, monkeypatch):
    lane.sites["B0ASTOCK02"] = 1  # 出典が足りない在庫には頼まない
    _stock(monkeypatch, ["B0ASTOCK01", "B0ASTOCK02", "B0ASTOCK03", "B0ASTOCK04"])
    assert _run_ahead(lane, Writer([wresult(article(A1))])) == 0
    st = _status(lane)
    assert [r["asin"] for r in events(lane, "pr")] == [A1]
    assert st["B0ASTOCK01"]["material_ahead"] and st["B0ASTOCK01"]["material_wait_until"] == "2026-11-29"
    assert "material_requested" not in st["B0ASTOCK02"]
    assert st["B0ASTOCK03"]["material_ahead"] and "B0ASTOCK04" not in st  # 2 件で止める
    row = events(lane, "stock_ahead")[0]
    assert (row["checked"], row["asked"]) == (3, 2)
    # もう 2 件頼んであるので、次は候補も見ない
    monkeypatch.setattr(wl, "backlog_origins", lambda *a, **k: pytest.fail("足りているのに候補を見た"))
    wl.stock_ahead(None, None, argparse.Namespace(stock_ahead=2), [], st, set(), TODAY, {})


def test_stock_ahead_does_not_count_stock_that_will_not_be_written(lane, monkeypatch):
    """書かなくなった古い商品と、記事が公開された本は枠に数えない (2027-01-02 は 60 件中 44 件)。"""
    _stock(monkeypatch, ["B0HNEW0001", "B0HNEW0002"])
    monkeypatch.setattr(wl, "worth_effort", lambda a, cluster=False: cluster or a.startswith("B0H"))
    monkeypatch.setattr(wl, "open_cluster_asins", lambda env, exclude=(): {"B0BCLUST01": "k"})
    book = "4834002721"
    Path("data/articles").mkdir(parents=True, exist_ok=True)
    Path(f"data/articles/2026-12-26-{book}.json").write_text("{}", encoding="utf-8")
    waits = ["B0AOLD0001", "B0BCLUST01", "B0AINTENT1", "B0HWAIT001", book]
    status = {a: _wait_row(material_ahead=True) for a in waits}
    env = wl.Env(runner=lane.world, writer=Writer([]), python="py", clock=lambda: NOW)
    intent = {"B0AINTENT1": {"pool": "demand"}, book: {"pool": "demand"}}
    assert wl.ahead_writable(env, waits, intent) == {"B0BCLUST01", "B0AINTENT1", "B0HWAIT001"}
    seen = []
    monkeypatch.setattr(wl, "backlog_origins", lambda *a, **k: seen.append(1) or [])

    class Log:
        def add(self, event, **kw):
            seen.append((event, kw))
    args = argparse.Namespace(stock_ahead=3)
    wl.stock_ahead(env, Log(), args, [], status, set(), TODAY, {}, intent=intent)
    assert seen == []  # 書く 3 件で足りている
    args.stock_ahead = 4
    wl.stock_ahead(env, Log(), args, [], status, set(), TODAY, {}, intent=intent)
    assert seen == [1, ("stock_ahead", {"checked": 0, "asked": 0, "arrived": 0, "waiting": 3, "stale": 2})]


def test_stock_ahead_failure_does_not_stop_the_run(lane, monkeypatch):
    def boom(*a, **k):
        raise OSError("disk")
    monkeypatch.setattr(wl, "stock_ahead", boom)
    assert _run_ahead(lane, Writer([wresult(article(A1))])) == 0
    assert [r["asin"] for r in events(lane, "pr")] == [A1]
    assert [e["stage"] for e in events(lane, "error")] == ["stock_ahead"]


def test_stock_ahead_does_not_jump_the_queue_or_hold_slots(lane):
    import source_status
    today = dt.date.fromisoformat(TODAY)
    status = {A1: _wait_row(material_ahead=True), A2: _wait_row("2026-11-01", "2026-11-15", material_ahead=True)}
    _write_experience(lane, A1)
    assert wl.material_arrived(status, today) == [] and wl.material_held(status, today) == 0
    assert source_status.material_ready(status, today) == []
    assert wl.ahead_split(status, today) == ({A1}, set())
    # マイニングと Muse への依頼には載る。今日書きたい商品の待ちより後ろ
    status[A3] = _wait_row()
    assert source_status.material_requested_asins(status) == [A3, A2, A1]


def test_ahead_stock_in_an_urgent_pool_waits_only_the_normal_days(monkeypatch):
    day = dt.date(2026, 11, 15)
    e = {"material_requested": "2026-11-14", "material_wait_until": "2026-11-28", "material_ahead": True}
    monkeypatch.setattr(wl, "required_non_sales_sites", lambda a: 2)
    ranking, stock = {"pool": "ranking-sniper"}, {"pool": "sourced-backlog"}
    assert not wl.ahead_wait_over(e, A1, ranking, day)
    assert wl.ahead_wait_over(e, A1, ranking, day + dt.timedelta(days=1))
    assert not wl.ahead_wait_over(e, A1, stock, day + dt.timedelta(days=1))
    assert not wl.ahead_wait_over({**e, "material_ahead": None}, A1, ranking, day + dt.timedelta(days=1))
    monkeypatch.setattr(wl, "required_non_sales_sites", lambda a: 1)
    assert wl.ahead_wait_over(e, A1, ranking, day)


def test_expired_ahead_stock_is_written_without_material(lane, monkeypatch):
    _stock(monkeypatch, [A2])
    _save_status(lane, {A2: _wait_row("2026-11-01", "2026-11-15", material_ahead=True)})
    lane.picked["origins"] = []
    assert lane.run(Writer([wresult(article(A2))]), "--max-articles", "1", "--stock-ahead", "0") == 0
    assert [r["asin"] for r in events(lane, "pr")] == [A2]
    assert "material_requested" not in _status(lane)[A2]


def test_backlog_puts_arrived_stock_first_and_skips_waiting(lane, monkeypatch):
    _stock(monkeypatch, [A1, A2, A3])
    status = {A2: _wait_row(material_ahead=True), A3: _wait_row(material_ahead=True)}
    _write_experience(lane, A3)
    env = wl.Env(runner=lane.world, writer=Writer([]), python="py", clock=lambda: NOW)
    assert [o["asin"] for o in wl.backlog_origins(env, [], [], set(), 10, status)] == [A3, A1]


def test_arrived_stock_is_written_and_marks_are_cleared(lane, monkeypatch):
    _prompt_with_experience(monkeypatch)
    _stock(monkeypatch, [A2, A3])
    _save_status(lane, {A3: _wait_row(material_ahead=True)})
    _write_experience(lane, A3)
    lane.picked["origins"] = []
    assert lane.run(Writer([wresult(article(A3))]), "--max-articles", "1", "--stock-ahead", "0") == 0
    pr = events(lane, "pr")[0]
    assert pr["asin"] == A3 and pr["experience_in_prompt"] is True and pr["pool"] == "sourced-backlog"
    assert "material_ahead" not in _status(lane)[A3]


def test_stock_ahead_is_off_for_dry_run_and_arrived_only(lane, monkeypatch):
    _stock(monkeypatch, ["B0ASTOCK01"])
    _run_ahead(lane, Writer([wresult(article(A1))]), "--dry-run")
    _run_ahead(lane, Writer([]), "--arrived-only")
    assert events(lane, "stock_ahead") == []


# ---------------------------------------------------------------- 出典で繰り返し落ちた商品

OLD1, OLD2, NEW1 = "https://old-one.example.com/a", "https://old-two.example.net/b", "https://new.example.org/c"


def _fail(asin=A1, reasons=("quality_gate:sources_v5",), run_id="r1", **kw):
    return {"ts": "2026-10-01T00:00:00Z", "jst_date": "2026-10-01", "run_id": run_id, "event": "failed",
            "asin": asin, "reasons": list(reasons), **kw}


def _spent_env(offered, cited=()):
    return SimpleNamespace(spent={A1: {"offered": {wl.normalize_url(u) for u in offered},
                                       "cited": {wl.normalize_url(u) for u in cited}}})


def _usable(env, urls, need, asin=A1):
    return wl.usable_sources(env, asin, ({}, {}, list(urls), ["x"] * len(urls)), need)[2]


def test_spent_sources_counts_only_source_failures_since_last_pr(tmp_path):
    f = _fail(offered=[OLD1], cited=[OLD1])
    assert wl.spent_sources([f], tmp_path) == {}
    assert wl.spent_sources([f, _fail(reasons=("parse",))], tmp_path) == {}
    assert wl.spent_sources([f, {"event": "pr", "asin": A1}, f], tmp_path) == {}
    # 渡した出典は全部の回の和、記事が使った出典は最後の回のもの
    got = wl.spent_sources([f, _fail(reasons=("source_not_citable",), offered=[OLD2], cited=[])], tmp_path)
    assert got == {A1: {"offered": {wl.normalize_url(OLD1), wl.normalize_url(OLD2)}, "cited": set()}}


def test_spent_sources_reads_prompt_for_rows_without_offered(tmp_path):
    rows = [_fail(run_id="r1"), _fail(run_id="r2")]
    assert wl.spent_sources(rows, tmp_path) == {}  # 何を渡したか分からなければ今までどおり
    d = tmp_path / "runs" / "r2" / A1
    d.mkdir(parents=True)
    # 書き手が使ってよいと伝えたもの (抜粋付き) だけを「渡した」と数える
    (d / "prompt.txt").write_text(
        f"   - {OLD1} (題)\n     抜粋 (システムが取得): x\n   - {OLD2} (題)\n     参考 (開いて確かめる): y\n"
        f"   - {NEW1} (題)\n     システムからは開けなかった\n", encoding="utf-8")
    assert wl.spent_sources(rows, tmp_path)[A1]["offered"] == {wl.normalize_url(OLD1)}


def test_usable_sources_always_needs_a_new_page():
    env = _spent_env([OLD1, OLD2], cited=[OLD1, OLD2])
    assert _usable(env, [OLD1, OLD2], 2) == [OLD1]      # 渡し済みだけでは届かない
    assert _usable(env, [OLD1], 1) == []
    assert _usable(env, [OLD1, NEW1], 2) == [OLD1, NEW1]  # 使えた 1 サイト + 新しい 1 サイト
    assert _usable(_spent_env([OLD1, OLD2]), [OLD1, OLD2, NEW1], 2) == [NEW1]
    assert _usable(env, [OLD1, OLD2], 2, asin=A2) == [OLD1, OLD2]  # ほかの商品は変えない


def _write_ledger(lane, rows):
    lane.state.mkdir(parents=True, exist_ok=True)
    with open(lane.state / "ledger.jsonl", "a", encoding="utf-8") as f:
        f.writelines(json.dumps(r) + "\n" for r in rows)


def test_repeated_source_failure_does_not_return_by_date(lane):
    """2 回落ちてから何日たっても、渡し済みの出典だけなら書き手を呼ばない。"""
    lane.picked["origins"] = lane.picked["origins"][:1]
    _write_ledger(lane, [_fail(offered=CITABLE[:2], cited=CITABLE[:1])] * 2)
    w = Writer([])
    assert lane.run(w) == 0
    assert w.calls == [] and [r["asin"] for r in events(lane, "skip_sources")] == [A1]
    assert _status(lane)[A1]["state"] == "insufficient"
    # 出典の不合格は日数の待ちに入れない (新しい出典が届いた日に書ける)
    assert json.loads(Path(lane.seen["closed_path"]).read_text(encoding="utf-8")) == []


def test_single_source_failure_is_retried_as_before(lane):
    _write_ledger(lane, [_fail(offered=CITABLE[:2], cited=[])])
    w = Writer([wresult(article(A1))])
    lane.run(w, "--max-articles", "1")
    assert len(events(lane, "pr")) == 1
    rows = json.loads(Path(lane.seen["closed_path"]).read_text(encoding="utf-8"))
    assert [r["title"] for r in rows] == [f"[k8-writer] 不合格: {A1}"]


def test_forced_asin_ignores_repeated_failures(lane):
    _write_ledger(lane, [_fail(offered=CITABLE[:2], cited=[])] * 2)
    w = Writer([wresult(article(A1))])
    lane.run(w, "--asin", A1)
    assert len(events(lane, "pr")) == 1


def test_new_page_brings_the_product_back(lane, monkeypatch):
    _write_ledger(lane, [_fail(offered=[OLD1, OLD2], cited=[OLD1])] * 2)
    urls = [OLD1, OLD2, CITABLE[0]]
    monkeypatch.setattr(wl, "precheck", lambda asin, fetch, cand=None, page_blocks=None: (
        {"third": [], "prior": []}, {u: ("ok", "x", ["33506"], 200) for u in urls}, urls, ["a", "b", "c"]))
    seen = {}
    monkeypatch.setattr(bjp, "citable_urls", lambda cand, excerpts: urls)

    def check(env, wr, asin, today, allowed, citable):
        seen["citable"] = list(citable)
        return [], 97

    monkeypatch.setattr(wl, "check_article", check)
    lane.run(Writer([wresult(article(A1))]), "--max-articles", "1")
    assert len(events(lane, "pr")) == 1
    assert seen["citable"] == urls  # プロンプトに出る出典は、数に入れなくても使ってよい


def test_second_source_failure_records_sources_and_marks_short(lane):
    lane.picked["origins"] = lane.picked["origins"][:1]
    _write_ledger(lane, [_fail(offered=CITABLE[:2], cited=[])])
    lane.world.gate_rc = 2
    lane.world.gate_out = "    - sources_v5: x\n"
    lane.run(Writer([wresult(article(A1)), wresult(article(A1))]), "--max-articles", "1")
    f = events(lane, "failed")[-1]
    assert f["offered"] == sorted(CITABLE[:2]) == f["cited"]
    st = _status(lane)[A1]
    assert st["state"] == "insufficient" and st["sites"] == 1 and st["need"] == 2


def test_other_paths_do_not_revive_spent_sources(lane):
    """記事の点検 (recheck_articles) も、渡し済みの出典だけでは書き直し待ちに戻さない。"""
    env = _spent_env(CITABLE[:2])
    env.fetch, env.now = None, lambda: NOW
    status = {a: {"state": "article_short", "checked_urls": [], "recheck_after": "2026-01-01"} for a in (A1, A2)}
    wl.recheck_articles(env, wl.Ledger(lane.state, "r", env), SimpleNamespace(max_prechecks=9), status, TODAY,
                        {"prechecked": 0})
    assert status[A1]["state"] == "article_short" and status[A2]["state"] == "writable_article"


def test_second_failure_of_a_rewrite_becomes_article_short(lane):
    lane.picked["origins"] = [{"asin": A1, "pool": "rewrite-queue", "source_keyword": None}]
    _write_ledger(lane, [_fail(offered=CITABLE[:2], cited=[])])
    lane.world.gate_rc = 2
    lane.world.gate_out = "    - sources_v5: x\n"
    lane.run(Writer([wresult(article(A1)), wresult(article(A1))]), "--max-articles", "1", "--max-rewrites", "1")
    assert _status(lane)[A1]["state"] == "article_short"
