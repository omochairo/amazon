"""sourced_backlog と記事レーンへの接続 (navi-brain#170 D1) のテスト。Web・gh は呼ばない。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import sourced_backlog as sb  # noqa: E402
import writer_lane as wl  # noqa: E402
from test_writer_lane import Writer, article, events, lane, wresult  # noqa: E402,F401

A4 = "B0DDDDDDD4"


def put(per, asin, urls, fetched="2026-11-20T00:00:00+00:00", dead=(), amazon=True, item=None,
        status=None):
    d = per / asin
    d.mkdir(parents=True, exist_ok=True)
    srcs = []
    for u in urls:
        s = {"url": u, "host": u.split("/")[2], "title": "t"}
        if u in dead:
            s["link"] = {"status": "dead"}
        srcs.append(s)
    (d / "third_party_sources.json").write_text(json.dumps({"asin": asin, "sources": srcs}), encoding="utf-8")
    if amazon:
        it = {"asin": asin, "title": "x", "seller": "Amazon.co.jp", "availability": "在庫あり。"}
        it.update(item or {})
        doc = {"asin": asin, "fetched_at": fetched, "item": it}
        if status:
            doc["status"] = status
        (d / "amazon.json").write_text(json.dumps(doc), encoding="utf-8")


TWO = ["https://review.example.jp/a", "https://blog.example.com/b"]


def test_candidates_two_sites_newest_first(tmp_path):
    per = tmp_path / "per"
    put(per, "B0AAAAAAA1", TWO, fetched="2026-10-01T00:00:00+00:00")
    put(per, "B0AAAAAAA2", TWO, fetched="2026-11-30T00:00:00+00:00")
    # 同じサイトの 2 ページは 1 サイト
    put(per, "B0AAAAAAA3", ["https://review.example.jp/a", "https://review.example.jp/b"])
    # リンク切れは数えない
    put(per, "B0AAAAAAA4", TWO, dead={TWO[1]})
    # 通販は数えない
    put(per, "B0AAAAAAA5", [TWO[0], "https://www.amazon.co.jp/dp/B0AAAAAAA5/"])
    # 商品データが無いと書けない
    put(per, "B0AAAAAAA6", TWO, amazon=False)
    put(per, "B0AAAAAAA7", TWO)  # 除外
    put(per, "B0AAAAAAA8", TWO)  # blocklist
    got = sb.candidates({"B0AAAAAAA7"}, 10, per_dir=str(per), blocked={"B0AAAAAAA8"})
    assert got == ["B0AAAAAAA2", "B0AAAAAAA1"]
    assert sb.candidates(set(), 1, per_dir=str(per)) == ["B0AAAAAAA2"]
    assert sb.candidates(set(), 0, per_dir=str(per)) == []
    assert sb.candidates(set(), 5, per_dir=str(tmp_path / "missing")) == []


def test_candidates_named_first_among_unchecked(tmp_path):
    per = tmp_path / "per"
    put(per, "B0AAAAAAA1", TWO, fetched="2026-11-30T00:00:00+00:00")
    put(per, "B0AAAAAAA2", TWO, fetched="2026-07-01T00:00:00+00:00")
    put(per, "B0AAAAAAA3", TWO, fetched="2026-08-01T00:00:00+00:00")
    score = {"B0AAAAAAA1": 0, "B0AAAAAAA2": 2, "B0AAAAAAA3": 2}
    got = sb.candidates(set(), 3, per_dir=str(per), checked={"B0AAAAAAA3"},
                        named=lambda d, a: score[a])
    assert got == ["B0AAAAAAA2", "B0AAAAAAA1", "B0AAAAAAA3"]

    def broken(d, a):
        raise ValueError(a)
    assert sb.candidates(set(), 1, per_dir=str(per), named=broken) == ["B0AAAAAAA1"]


def test_named_sites_counts_title_and_snippet_matches(tmp_path, monkeypatch):
    import build_jules_prompt as bjp
    per = tmp_path / "per"
    urls = TWO + ["https://third.example.net/c"]
    put(per, "B0AAAAAAA1", urls, item={"title": "テスト社 ABC-1234 積み木"})
    p = per / "B0AAAAAAA1" / "third_party_sources.json"
    data = json.loads(p.read_text(encoding="utf-8"))
    monkeypatch.setattr(bjp, "rare_tokens", lambda asin: {"ABC-1234"})
    assert sb.named_sites(str(per), "B0AAAAAAA1") == 0
    data["sources"][0]["title"] = "ABC-1234 を遊んだ"
    p.write_text(json.dumps(data), encoding="utf-8")
    assert sb.named_sites(str(per), "B0AAAAAAA1") == 1
    for src in data["sources"][1:]:
        src["snippet"] = "型番 ABC-1234"
    p.write_text(json.dumps(data), encoding="utf-8")
    assert sb.named_sites(str(per), "B0AAAAAAA1") == sb.MIN_SITES


def test_candidates_genre_and_defer_do_not_use_up_cap(tmp_path):
    per = tmp_path / "per"
    put(per, "B0AAAAAAA1", TWO, fetched="2026-11-30T00:00:00+00:00")
    put(per, "B0AAAAAAA2", TWO, fetched="2026-11-29T00:00:00+00:00")
    put(per, "B0AAAAAAA3", TWO, fetched="2026-11-28T00:00:00+00:00")

    class Scorer:
        @staticmethod
        def score_asin(a):
            return a

        @staticmethod
        def should_defer(s):
            return s == "B0AAAAAAA2"

    got = sb.candidates(set(), 1, per_dir=str(per), genre_flagged=lambda a: a == "B0AAAAAAA1",
                        scorer=Scorer)
    assert got == ["B0AAAAAAA3"]


def test_candidates_unchecked_first(tmp_path):
    per = tmp_path / "per"
    put(per, "B0AAAAAAA1", TWO, fetched="2026-11-30T00:00:00+00:00")  # 試し済み・新しい
    put(per, "B0AAAAAAA2", TWO, fetched="2026-07-01T00:00:00+00:00")
    put(per, "B0AAAAAAA3", TWO, fetched="2026-09-01T00:00:00+00:00")
    got = sb.candidates(set(), 3, per_dir=str(per), checked={"B0AAAAAAA1"})
    assert got == ["B0AAAAAAA3", "B0AAAAAAA2", "B0AAAAAAA1"]


def test_candidates_sns_count_as_one_site_and_broken_rows(tmp_path):
    per = tmp_path / "per"
    put(per, "B0AAAAAAA1", ["https://www.youtube.com/watch?v=1", "https://x.com/a/status/1"])
    put(per, "B0AAAAAAA2", ["https://www.youtube.com/watch?v=1", TWO[0]])
    d = per / "B0AAAAAAA3"
    d.mkdir()
    (d / "third_party_sources.json").write_text(json.dumps({"sources": [
        {"url": 5}, {"url": "http://[::1/x", "host": None}, "junk",
        {"url": TWO[0], "host": 7}, {"url": TWO[1]}]}), encoding="utf-8")
    put(per, "B0AAAAAAA3", [], amazon=True)
    (d / "third_party_sources.json").write_text(json.dumps({"sources": [
        {"url": 5}, {"url": "http://[::1/x"}, "junk", {"url": TWO[0], "host": 7}, {"url": TWO[1]}]}),
        encoding="utf-8")
    (per / "B0AAAAAAA4").mkdir()
    (per / "B0AAAAAAA4" / "third_party_sources.json").write_text("{broken", encoding="utf-8")
    assert sorted(sb.candidates(set(), 10, per_dir=str(per))) == ["B0AAAAAAA2", "B0AAAAAAA3"]


def test_candidates_skip_items_regular_pool_drops(tmp_path):
    per = tmp_path / "per"
    put(per, "B0AAAAAAA1", TWO)
    put(per, "B0AAAAAAA2", TWO, status="gone")
    put(per, "B0AAAAAAA3", TWO, item={"seller": "よく知らない転売屋"})
    put(per, "B0AAAAAAA4", TWO, item={"availability": "残り2点 ご注文はお早めに"})
    put(per, "B0AAAAAAA5", TWO, item={"title": ""})
    put(per, "B0AAAAAAA6", TWO, item={"seller": ""})
    assert sb.candidates(set(), 10, per_dir=str(per)) == ["B0AAAAAAA1"]


def test_backlog_respects_closed_cooldown(lane, monkeypatch):
    _backlog_setup(lane, monkeypatch)
    # 台帳の不合格 (書き直しても落ちた) は #9239 の冷却で外れる
    lane.state.mkdir(parents=True, exist_ok=True)
    # 冷却 (article_pick.exclude_recently_failed) は実際の現在時刻で判定する
    import datetime as dt
    ts = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    row = {"event": "failed", "asin": A4, "ts": ts}
    (lane.state / "ledger.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
    lane.run(Writer([]), "--max-articles", "2")
    assert events(lane, "run_end")[-1]["backlog"] == 0


def _backlog_setup(lane, monkeypatch):
    import score_per_asin_info
    import genre_gate
    put(lane.repo / "data" / "raw" / "per_asin", A4, TWO)
    monkeypatch.setattr(score_per_asin_info, "should_defer", lambda s: False)
    monkeypatch.setattr(score_per_asin_info, "score_asin", lambda a: {})
    monkeypatch.setattr(genre_gate, "is_flagged_snapshot", lambda d, a: False)
    # 通常の候補は 3 件とも出典不足で外れる
    for a in list(lane.sites):
        lane.sites[a] = 0


def test_backlog_appended_after_regular_candidates(lane, monkeypatch):
    _backlog_setup(lane, monkeypatch)
    w = Writer([wresult(article(A4))])
    assert lane.run(w, "--max-articles", "2") == 0
    prs = events(lane, "pr")
    assert [p["asin"] for p in prs] == [A4]
    skipped = [r["asin"] for r in events(lane, "skip_sources")]
    assert skipped[:3] == [o["asin"] for o in lane.picked["origins"]]
    end = events(lane, "run_end")[-1]
    assert end["backlog"] == 1 and end["candidates"] == 4
    rows = [json.loads(x) for x in (lane.state / "origin_input.jsonl").read_text(encoding="utf-8").splitlines()]
    assert rows == [{"asin": A4, "pool": "sourced-backlog", "source_keyword": None,
                     # #4841 A: プロンプトに体験談素材を入れたか (この商品には無い)
                     "experience_in_prompt": False, "experience_generated_at": None,
                     # navi-brain#185 U3: Muse の購入者の声を渡したか (この商品には無い)
                     "voices_in_prompt": False}]


def test_backlog_off_and_excludes_in_flight(lane, monkeypatch):
    _backlog_setup(lane, monkeypatch)
    lane.run(Writer([]), "--max-articles", "2", "--max-backlog", "0")
    assert events(lane, "pr") == [] and "backlog" not in events(lane, "run_end")[-1]
    # open PR に出ている商品は足さない
    lane.world.open_titles = [f"[k8-writer] 記事生成: {A4}"]
    lane.run(Writer([]), "--max-articles", "2")
    assert events(lane, "run_end")[-1]["backlog"] == 0


def test_backlog_error_does_not_stop_run(lane, monkeypatch):
    _backlog_setup(lane, monkeypatch)
    lane.sites["B0AAAAAAA1"] = 2

    def boom(*a, **k):
        raise OSError("disk")

    monkeypatch.setattr(sb, "candidates", boom)
    assert lane.run(Writer([wresult(article("B0AAAAAAA1"))]), "--max-articles", "2", "--stock-ahead", "0") == 0
    assert [p["asin"] for p in events(lane, "pr")] == ["B0AAAAAAA1"]
    assert [e["stage"] for e in events(lane, "error")] == ["backlog"]
    assert events(lane, "run_end")[-1]["backlog"] == 0


def test_manual_asin_skips_backlog(lane, monkeypatch):
    _backlog_setup(lane, monkeypatch)
    lane.sites["B0AAAAAAA1"] = 2
    lane.run(Writer([wresult(article("B0AAAAAAA1"))]), "--max-articles", "2", "--asin", "B0AAAAAAA1")
    assert "backlog" not in events(lane, "run_end")[-1]


def test_origin_pool_accepted():
    import record_asin_origin
    assert sb.POOL in record_asin_origin.POOLS


def test_candidates_prefer_comes_first(tmp_path):
    # navi-brain#218 C4: まとめの予定表に当たる商品は、まだ見ていない新しい商品より前
    per = tmp_path / "per"
    put(per, "B0AAAAAAA1", TWO, fetched="2026-11-30T00:00:00+00:00")
    put(per, "B0AAAAAAA2", TWO, fetched="2026-07-01T00:00:00+00:00")
    put(per, "B0AAAAAAA3", TWO, fetched="2026-09-01T00:00:00+00:00")
    got = sb.candidates(set(), 2, per_dir=str(per), checked={"B0AAAAAAA2"}, prefer={"B0AAAAAAA2"})
    assert got == ["B0AAAAAAA2", "B0AAAAAAA1"]


def test_candidates_prefer_rank_orders_clusters(tmp_path):
    # 急ぐ予定 (順位 0) の古い商品が、急がない予定 (順位 1) の新しい商品より前。見たことのある商品は後
    per = tmp_path / "per"
    put(per, "B0AAAAAAA1", TWO, fetched="2026-11-30T00:00:00+00:00")
    put(per, "B0AAAAAAA2", TWO, fetched="2026-07-01T00:00:00+00:00")
    put(per, "B0AAAAAAA3", TWO, fetched="2026-12-01T00:00:00+00:00")
    put(per, "B0AAAAAAA4", TWO, fetched="2026-12-02T00:00:00+00:00")
    got = sb.candidates(set(), 4, per_dir=str(per), checked={"B0AAAAAAA4"},
                        prefer={"B0AAAAAAA1": 1, "B0AAAAAAA2": 0, "B0AAAAAAA4": 0})
    assert got == ["B0AAAAAAA2", "B0AAAAAAA1", "B0AAAAAAA4", "B0AAAAAAA3"]


def test_backlog_cluster_order_and_origin(lane, monkeypatch):
    # 予定表の急ぐ順で選び、出自に予定の key を残す
    import cluster_plan
    _backlog_setup(lane, monkeypatch)
    seen = {}

    def fake_candidates(ex, cap, **kw):
        seen.update(kw["prefer"])
        return ["B0AAAAAAA2", "B0AAAAAAA3"]
    monkeypatch.setattr(sb, "candidates", fake_candidates)
    monkeypatch.setattr(cluster_plan, "load", lambda *a, **k: [])
    monkeypatch.setattr(cluster_plan, "open_clusters", lambda *a, **k: [])
    monkeypatch.setattr(cluster_plan, "backlog_asins", lambda *a, **k: [
        ("B0AAAAAAA2", "urgent"), ("B0AAAAAAA4", "later"), ("B0AAAAAAA5", "urgent")])
    got = []
    orig = wl.backlog_origins
    monkeypatch.setattr(wl, "backlog_origins", lambda *a, **k: got.extend(orig(*a, **k)) or [])
    lane.run(Writer([wresult(article("B0AAAAAAA1"))]), "--max-articles", "1", "--stock-ahead", "0")
    assert seen == {"B0AAAAAAA2": 0, "B0AAAAAAA4": 1, "B0AAAAAAA5": 0}
    assert [o.get("cluster") for o in got] == ["urgent", None]


def test_candidates_high_price_breaks_ties_only(tmp_path):
    per = tmp_path / "per"
    new, old = "2026-11-30T00:00:00+00:00", "2026-07-01T00:00:00+00:00"
    put(per, "B0AAAAAAA1", TWO, fetched=new, item={"price": 4999, "brand": "タカラトミー"})
    put(per, "B0AAAAAAA2", TWO, fetched=old, item={"price": 5000, "brand": "タカラトミー"})
    put(per, "B0AAAAAAA3", TWO, fetched=old, item={"price": 9800, "brand": "zzqx"})  # 格付けの無い品
    got = sb.candidates(set(), 3, per_dir=str(per))
    assert got == ["B0AAAAAAA2", "B0AAAAAAA1", "B0AAAAAAA3"]
    # 売れ筋・需要の商品と、出典に商品の名前が出る商品は、安くても先のまま
    assert sb.candidates(set(), 3, per_dir=str(per),
                         wanted=lambda a: 1 if a == "B0AAAAAAA3" else 0)[0] == "B0AAAAAAA3"
    assert sb.candidates(set(), 3, per_dir=str(per),
                         named=lambda d, a: 2 if a == "B0AAAAAAA1" else 0)[0] == "B0AAAAAAA1"
