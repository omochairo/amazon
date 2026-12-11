import io
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import schedule_skip_guard as g  # noqa: E402

NOW = datetime(2026, 12, 11, 6, 0, tzinfo=timezone.utc)


def run(i, created, conclusion="success", title="Diagram post", event="workflow_dispatch"):
    return {"databaseId": i, "createdAt": created, "conclusion": conclusion,
            "displayTitle": title, "event": event}


def ids(rs):
    return [r["databaseId"] for r in rs]


def posted(_rid):
    return {"guard": "skipped", "post": "success"}


def test_recent_dispatch_skips():
    runs = [run(2, "2026-12-11T03:01:00Z"), run(1, "2026-12-10T03:00:00Z")]
    assert ids(g.recent_posts(runs, 99, 20, NOW, "post", posted)) == [2]


def test_old_runs_do_not_skip():
    # 前の日の 12:00 の投稿から 21 時間後に来た遅れの schedule は出す
    assert g.recent_posts([run(1, "2026-12-10T09:00:00Z")], 99, 20, NOW, "post", posted) == []


def test_dispatch_skipped_by_guard_is_not_a_post():
    # K8 の起動が guard に飛ばされた回 (post=skipped・run は success) は投稿として数えない
    jobs = {5: {"guard": "success", "post": "skipped"}}
    assert g.recent_posts([run(5, "2026-12-11T03:00:00Z")], 99, 22, NOW, "post", jobs.__getitem__) == []


def test_dispatch_after_late_schedule_skips_within_12h():
    # 12-11 の実例: 予備の schedule が 04:11 UTC に投稿 → 11:00 UTC の K8 の起動は飛ばす
    at = datetime(2026, 12, 11, 11, 0, tzinfo=timezone.utc)
    jobs = {7: {"guard": "success", "publish": "success"}}
    runs = [run(7, "2026-12-11T04:11:20Z", event="schedule")]
    assert ids(g.recent_posts(runs, 99, 12, at, "publish", jobs.__getitem__)) == [7]
    # 前の日の K8 の起動 (24 時間前) では飛ばさない
    jobs2 = {6: {"guard": "skipped", "publish": "success"}}
    assert g.recent_posts([run(6, "2026-12-10T11:00:05Z")], 99, 12, at, "publish", jobs2.__getitem__) == []


def test_self_failed_and_dry_run_are_ignored():
    runs = [
        run(99, "2026-12-11T05:59:00Z"),
        run(3, "2026-12-11T05:00:00Z", conclusion="failure"),
        run(4, "2026-12-11T05:00:00Z", title="Diagram post (dry-run)"),
        run(5, "2026-12-11T05:00:00Z", conclusion=None),
    ]
    assert g.recent_posts(runs, 99, 20, NOW, "post", posted) == []


def test_schedule_counts_only_when_post_job_ran():
    jobs = {7: {"guard": "success", "post": "skipped"}, 8: {"guard": "success", "post": "success"}}
    runs = [run(7, "2026-12-11T01:00:00Z", event="schedule"), run(8, "2026-12-11T02:00:00Z", event="schedule")]
    assert ids(g.recent_posts(runs, 99, 20, NOW, "post", jobs.__getitem__)) == [8]
    # ジョブを見られないときは数えない
    assert g.recent_posts(runs, 99, 20, NOW) == []
    assert g.recent_posts([run(9, "2026-12-11T05:00:00Z")], 99, 20, NOW) == []


def test_main_prints_output_line(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps([])))
    assert g.main(["--run-id", "1", "--repo", "o/r"]) == 0
    assert capsys.readouterr().out.strip() == "skip=false"
