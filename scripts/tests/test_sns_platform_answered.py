"""ブラウザで直接返した Threads の返信を answered にする経路のテスト。

運用者は送信レーンを使わず、Threads をブラウザで開いて返してから issue を close する。
sync は close を ignored にするので、検出側が自分の返信を見つけて answered に直す。
守りたいこと:
  1. 判定は replied_to.id の厳密一致だけ (同じスレッドに自分の返信があるだけでは直さない)
  2. ignored -> answered は通す。answered -> ignored は store 層で拒む
  3. 自投稿の一覧で届かない古い元投稿も、未返信のレコードがあれば読む
  4. Threads の取得が失敗した run では何も決めない
  5. ログには件数だけ (本文・ハンドルを出さない)
"""
from __future__ import annotations

import io
import json
import sys
from contextlib import redirect_stdout
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import fetch_sns_replies as fetch  # noqa: E402
import sns_inbox_store as store  # noqa: E402
import sync_sns_inbox_issues as sync  # noqa: E402


@pytest.fixture()
def d(tmp_path: Path) -> Path:
    return tmp_path / "inbox"


def _put(d: Path, native_id: str, parent: str = "media1", created: str = "2026-12-05T00:00:00+0000",
         **changes) -> str:
    rec = store.new_record(
        channel="threads", kind="reply", native_id=native_id, text="本文", author="someone",
        parent_id=parent, created_at=created,
    )
    store.record_new_items([rec], d)
    if changes:
        store.update_record(rec["id"], changes, d)
    return rec["id"]


# --------------------------------------------------------------------------
# store
# --------------------------------------------------------------------------

def test_ignored_can_become_answered_but_not_back(d: Path):
    rid = _put(d, "r1", status=store.STATUS_IGNORED, ignore_reason="x")
    store.update_record(rid, {"status": store.STATUS_ANSWERED}, d)
    assert store.load_records(d)[rid]["status"] == store.STATUS_ANSWERED
    store.update_record(rid, {"status": store.STATUS_IGNORED}, d)
    assert store.load_records(d)[rid]["status"] == store.STATUS_ANSWERED


def test_mark_answered_on_platform_updates_new_drafted_and_ignored(d: Path):
    a = _put(d, "r1")
    b = _put(d, "r2", status=store.STATUS_DRAFTED)
    c = _put(d, "r3", status=store.STATUS_IGNORED, ignore_reason=sync.IGNORE_REASON_CLOSED)
    untouched = _put(d, "r4")
    changed = store.mark_answered_on_platform("threads", {
        "r1": ("o1", "2026-12-05T01:00:00+0000"),
        "r2": ("o2", "2026-12-05T02:00:00+0000"),
        "r3": ("o3", "2026-12-05T03:00:00+0000"),
    }, d)
    recs = store.load_records(d)
    assert sorted(changed) == sorted([a, b, c])
    for rid, reply in ((a, "o1"), (b, "o2"), (c, "o3")):
        assert recs[rid]["status"] == store.STATUS_ANSWERED
        assert recs[rid]["reply_native_id"] == reply
        assert recs[rid]["answered_via"] == store.ANSWERED_VIA_PLATFORM
    assert recs[c]["answered_at"] == "2026-12-05T03:00:00+0000"
    assert recs[untouched]["status"] == store.STATUS_NEW


def test_mark_answered_on_platform_keeps_lane_sent_record(d: Path):
    rid = _put(d, "r1", status=store.STATUS_ANSWERED, reply_native_id="sent1",
               answered_at="2026-12-05T00:30:00Z")
    assert store.mark_answered_on_platform("threads", {"r1": ("o1", "t")}, d) == []
    rec = store.load_records(d)[rid]
    assert rec["reply_native_id"] == "sent1"
    assert "answered_via" not in rec


def test_mark_answered_on_platform_ignores_other_channels(d: Path):
    rec = store.new_record(channel="bluesky", kind="reply", native_id="r1", text="x")
    store.record_new_items([rec], d)
    assert store.mark_answered_on_platform("threads", {"r1": ("o1", "t")}, d) == []


# --------------------------------------------------------------------------
# fetch: 自分の返信の拾い方
# --------------------------------------------------------------------------

CUTOFF = fetch._parse_iso("2026-01-01T00:00:00+00:00")


def test_own_reply_is_matched_by_replied_to_only(monkeypatch):
    """相手1 → 自分 → 相手2 で、相手2 を返したことにしない。"""
    payload = {"data": [
        {"id": "r1", "username": "papa", "text": "a", "timestamp": "2026-12-05T00:00:00+0000",
         "replied_to": {"id": "media1"}},
        {"id": "o1", "username": "me", "text": "b", "timestamp": "2026-12-05T01:00:00+0000",
         "replied_to": {"id": "r1"}},
        {"id": "r2", "username": "papa", "text": "c", "timestamp": "2026-12-05T02:00:00+0000",
         "replied_to": {"id": "o1"}},
        {"id": "o2", "username": "me", "text": "補足", "timestamp": "2026-12-05T03:00:00+0000",
         "replied_to": {"id": "media1"}},
    ]}
    monkeypatch.setattr(fetch, "_request", lambda url, **kw: payload)
    own: dict = {}
    out = fetch._fetch_thread_replies("media1", "tok", "me", CUTOFF, own_replies=own)
    assert [r["native_id"] for r in out] == ["r1", "r2"]
    assert own["r1"] == ("o1", "2026-12-05T01:00:00+0000")
    assert "r2" not in own


def test_earliest_own_reply_wins(monkeypatch):
    payload = {"data": [
        {"id": "o2", "username": "me", "text": "2", "timestamp": "2026-12-05T05:00:00+00:00",
         "replied_to": {"id": "r1"}},
        {"id": "o1", "username": "me", "text": "1", "timestamp": "2026-12-05T01:00:00+00:00",
         "replied_to": {"id": "r1"}},
    ]}
    monkeypatch.setattr(fetch, "_request", lambda url, **kw: payload)
    own: dict = {}
    fetch._fetch_thread_replies("media1", "tok", "me", CUTOFF, own_replies=own)
    assert own["r1"][0] == "o1"


def test_conversation_follows_paging(monkeypatch):
    pages = {
        "first": {"data": [{"id": "r1", "username": "papa", "text": "a",
                            "replied_to": {"id": "media1"}}],
                  "paging": {"next": "https://graph.threads.net/next2"}},
        "https://graph.threads.net/next2": {"data": [
            {"id": "o1", "username": "me", "text": "b", "timestamp": "2026-12-05T01:00:00+00:00",
             "replied_to": {"id": "r1"}}]},
    }
    monkeypatch.setattr(
        fetch, "_request", lambda url, **kw: pages.get(url) or pages["first"],
    )
    own: dict = {}
    fetch._fetch_thread_replies("media1", "tok", "me", CUTOFF, own_replies=own)
    assert own["r1"][0] == "o1"


def test_parse_iso_reads_threads_offset_without_colon():
    a = fetch._parse_iso("2026-12-05T01:00:00+0000")
    b = fetch._parse_iso("2026-12-05T01:00:00+00:00")
    assert a is not None and a == b


def test_extra_parents_cap_is_applied_after_skipping_scanned(monkeypatch):
    """巡回済みの元投稿が上限の枠を食わない。"""
    read: list[str] = []

    def fake_request(url, **kw):
        path = urllib_path(url)
        if path.endswith("/me"):
            return {"id": "u1", "username": "me"}
        if path.endswith("/u1/threads"):
            return {"data": [{"id": f"s{i}", "timestamp": "2099-01-01T00:00:00+00:00"} for i in range(3)]}
        read.append(path.rsplit("/", 2)[-2])
        return {"data": []}

    monkeypatch.setenv("THREADS_ACCESS_TOKEN", "tok")
    monkeypatch.setattr(fetch, "_request", fake_request)
    monkeypatch.setattr(fetch, "MAX_EXTRA_PARENTS", 2)
    fetch.fetch_threads(14, own_replies={}, extra_parents=["s0", "s1", "s2", "old1", "old2", "old3"])
    assert read == ["s0", "s1", "s2", "old1", "old2"]


def test_reconcile_parents_picks_unanswered_within_window(d: Path):
    _put(d, "r1", parent="old-but-in-window", created="2026-11-20T00:00:00+0000",
         status=store.STATUS_IGNORED)
    _put(d, "r2", parent="answered-parent", status=store.STATUS_ANSWERED)
    _put(d, "r3", parent="too-old", created="2025-01-01T00:00:00+0000")
    _put(d, "r4", parent="new-parent", created="2026-12-06T00:00:00+0000")
    parents = fetch.reconcile_parents(store.load_records(d), window_days=10_000)
    assert "answered-parent" not in parents
    assert parents[:2] == ["new-parent", "old-but-in-window"]
    narrow = fetch.reconcile_parents(store.load_records(d), window_days=400)
    assert "too-old" not in narrow


def _fake_threads_api(conversations: dict[str, list[dict]], own_posts: list[str]):
    def fake_request(url, **kw):
        path = urllib_path(url)
        if path.endswith("/me"):
            return {"id": "u1", "username": "me"}
        if path.endswith("/u1/threads"):
            return {"data": [{"id": p, "timestamp": "2099-01-01T00:00:00+00:00"} for p in own_posts]}
        media = path.rsplit("/", 2)[-2]
        return {"data": conversations.get(media, [])}
    return fake_request


def urllib_path(url: str) -> str:
    import urllib.parse
    return urllib.parse.urlparse(url).path


def test_main_marks_browser_reply_answered_even_for_old_parent(monkeypatch, d: Path):
    """close で ignored になった古い元投稿の返信も、元投稿を個別に読んで answered にする。"""
    rid = _put(d, "r-old", parent="old-media", created="2026-11-20T00:00:00+0000",
               status=store.STATUS_IGNORED, ignore_reason=sync.IGNORE_REASON_CLOSED,
               issue_number=7, issue_closed=True)
    monkeypatch.setenv("SNS_INBOX_DIR", str(d))
    monkeypatch.setenv("THREADS_ACCESS_TOKEN", "tok")
    monkeypatch.setattr(fetch, "_request", _fake_threads_api(
        {"old-media": [
            {"id": "r-old", "username": "papa", "text": "a", "replied_to": {"id": "old-media"}},
            {"id": "o9", "username": "me", "text": "返したよ", "timestamp": "2026-11-21T00:00:00+0000",
             "replied_to": {"id": "r-old"}},
        ]},
        own_posts=[],
    ))
    monkeypatch.setattr(fetch, "_cutoff", lambda days: fetch._parse_iso("2026-11-01T00:00:00+00:00"))
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = fetch.main(["--channels", "threads", "--lookback-days", "14"])
    assert code == 0
    rec = store.load_records(d)[rid]
    assert rec["status"] == store.STATUS_ANSWERED
    assert rec["reply_native_id"] == "o9"
    out = buf.getvalue()
    assert "返信済みを検出 1 件" in out
    assert "返したよ" not in out and "papa" not in out


def test_main_dry_run_does_not_write(monkeypatch, d: Path):
    rid = _put(d, "r1", parent="m1", status=store.STATUS_IGNORED)
    monkeypatch.setenv("SNS_INBOX_DIR", str(d))
    monkeypatch.setenv("THREADS_ACCESS_TOKEN", "tok")
    monkeypatch.setattr(fetch, "_request", _fake_threads_api(
        {"m1": [{"id": "o1", "username": "me", "text": "x", "replied_to": {"id": "r1"}}]},
        own_posts=["m1"],
    ))
    with redirect_stdout(io.StringIO()) as buf:
        fetch.main(["--channels", "threads", "--dry-run"])
    assert store.load_records(d)[rid]["status"] == store.STATUS_IGNORED
    assert "返信済みを検出 1 件" in buf.getvalue()


def test_main_decides_nothing_when_threads_fails(monkeypatch, d: Path):
    rid = _put(d, "r1", parent="m1", status=store.STATUS_DRAFTED)
    monkeypatch.setenv("SNS_INBOX_DIR", str(d))
    monkeypatch.setenv("THREADS_ACCESS_TOKEN", "tok")

    def boom(url, **kw):
        raise fetch.ChannelError("HTTP 401: x", status=401)

    monkeypatch.setattr(fetch, "_request", boom)
    with redirect_stdout(io.StringIO()):
        code = fetch.main(["--channels", "threads"])
    assert code == 1
    assert store.load_records(d)[rid]["status"] == store.STATUS_DRAFTED


# --------------------------------------------------------------------------
# sync: 閉じ方の文面
# --------------------------------------------------------------------------

def test_issue_closed_by_human_is_relabelled_completed(d: Path):
    """close (= ignored・not_planned) のあとで返信が見つかったら、issue も completed に付け直す。"""
    rid = _put(d, "r1", status=store.STATUS_IGNORED, ignore_reason=sync.IGNORE_REASON_CLOSED,
               issue_number=12, issue_closed=True)
    store.mark_answered_on_platform("threads", {"r1": ("o1", "2026-12-05T01:00:00+0000")}, d)
    calls = []

    def gh(args, payload=None):
        calls.append((args, payload))
        if args[0].endswith("/issues") and "GET" in args:
            return [{"number": 12, "state": "closed", "body": sync.marker(rid)}]
        return {}

    stats = sync.sync("o/r", directory=d, gh=gh)
    assert stats["closed"] == 1 and stats["retired"] == 0
    assert [p for a, p in calls if "PATCH" in a] == [{"state": "closed", "state_reason": "completed"}]
    rec = store.load_records(d)[rid]
    assert (rec["status"], rec["issue_closed"]) == (store.STATUS_ANSWERED, True)
    # 2 回目の sync では何もしない
    calls.clear()
    assert sync.sync("o/r", directory=d, gh=gh)["closed"] == 0
    assert [a for a, _ in calls if "PATCH" in a or "POST" in a] == []


def test_close_comment_distinguishes_platform_reply():
    rec = {"status": store.STATUS_ANSWERED, "answered_at": "t", "answered_via": "platform"}
    assert "Threads 上の返信を検出" in sync.close_comment(rec)
    rec.pop("answered_via")
    assert sync.close_comment(rec).startswith("送信済み")


def test_platform_answered_open_issue_is_closed_as_completed(d: Path):
    rid = _put(d, "r1", issue_number=11)
    store.mark_answered_on_platform("threads", {"r1": ("o1", "2026-12-05T01:00:00+0000")}, d)
    calls = []

    def gh(args, payload=None):
        calls.append((args, payload))
        if args[0].endswith("/issues") and "GET" in args:
            body = sync.marker(rid)
            return [{"number": 11, "state": "open", "body": body}]
        return {}

    stats = sync.sync("o/r", directory=d, gh=gh)
    assert stats["closed"] == 1
    patch = [p for a, p in calls if a[0].endswith("/issues/11") and "PATCH" in a]
    assert patch == [{"state": "closed", "state_reason": "completed"}]
    comments = [p["body"] for a, p in calls if a[0].endswith("/issues/11/comments")]
    assert any("Threads 上の返信を検出" in c for c in comments)
    assert json.dumps(store.load_records(d)[rid]["issue_closed"]) == "true"
