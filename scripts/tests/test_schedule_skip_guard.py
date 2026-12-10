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


def test_recent_dispatch_skips():
    runs = [run(2, "2026-12-11T03:01:00Z"), run(1, "2026-12-10T03:00:00Z")]
    assert ids(g.recent_posts(runs, 99, 20, NOW)) == [2]


def test_old_runs_do_not_skip():
    # 前の日の 12:00 の投稿から 21 時間後に来た遅れの schedule は出す
    assert g.recent_posts([run(1, "2026-12-10T09:00:00Z")], 99, 20, NOW) == []


def test_self_failed_and_dry_run_are_ignored():
    runs = [
        run(99, "2026-12-11T05:59:00Z"),
        run(3, "2026-12-11T05:00:00Z", conclusion="failure"),
        run(4, "2026-12-11T05:00:00Z", title="Diagram post (dry-run)"),
        run(5, "2026-12-11T05:00:00Z", conclusion=None),
    ]
    assert g.recent_posts(runs, 99, 20, NOW) == []


def test_schedule_counts_only_when_post_job_ran():
    jobs = {7: {"guard": "success", "post": "skipped"}, 8: {"guard": "success", "post": "success"}}
    runs = [run(7, "2026-12-11T01:00:00Z", event="schedule"), run(8, "2026-12-11T02:00:00Z", event="schedule")]
    assert ids(g.recent_posts(runs, 99, 20, NOW, "post", jobs.__getitem__)) == [8]
    # ジョブを見られないときは schedule の run を数えない
    assert g.recent_posts(runs, 99, 20, NOW) == []


def test_main_prints_output_line(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps([])))
    assert g.main(["--run-id", "1", "--repo", "o/r"]) == 0
    assert capsys.readouterr().out.strip() == "skip=false"
