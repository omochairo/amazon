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


def test_dispatch_after_late_schedule_skips_within_20h():
    # 12-11 の実例: 予備の schedule が 04:11 UTC に投稿 → 11:00 UTC の K8 の起動は飛ばす
    at = datetime(2026, 12, 11, 11, 0, tzinfo=timezone.utc)
    jobs = {7: {"guard": "success", "publish": "success"}, 8: {"guard": "success", "publish": "success"}}
    runs = [run(7, "2026-12-11T04:11:20Z", event="schedule")]
    assert ids(g.recent_posts(runs, 99, 20, at, "publish", jobs.__getitem__)) == [7]
    # 前の日の分の予備が早朝 (23:00 UTC = 08:00 JST) に出た日も、20:00 JST の K8 は飛ばす
    runs = [run(8, "2026-12-10T23:00:00Z", event="schedule")]
    assert ids(g.recent_posts(runs, 99, 20, at, "publish", jobs.__getitem__)) == [8]
    # 前の日の K8 の起動 (24 時間前) では飛ばさない
    jobs2 = {6: {"guard": "skipped", "publish": "success"}}
    assert g.recent_posts([run(6, "2026-12-10T11:00:05Z")], 99, 20, at, "publish", jobs2.__getitem__) == []


def test_window_boundary():
    at = datetime(2026, 12, 11, 11, 0, tzinfo=timezone.utc)
    inside = run(1, "2026-12-10T15:00:01Z")
    outside = run(2, "2026-12-10T14:59:59Z")
    assert ids(g.recent_posts([inside, outside], 99, 20, at, "post", posted)) == [1]


class _Proc:
    def __init__(self, stdout):
        self.stdout = stdout


def test_gh_job_conclusions_retries_transient_failure():
    calls = []

    def runner(cmd, **kw):
        calls.append(cmd)
        if len(calls) < 3:
            raise g.subprocess.CalledProcessError(1, cmd)
        return _Proc(json.dumps({"jobs": [{"name": "post", "conclusion": "success"}]}))

    fetch = g.gh_job_conclusions("o/r", runner=runner, sleep=lambda s: None)
    assert fetch(5) == {"post": "success"}
    assert len(calls) == 3


def test_gh_job_conclusions_gives_up_after_tries():
    def runner(cmd, **kw):
        raise g.subprocess.CalledProcessError(1, cmd)

    fetch = g.gh_job_conclusions("o/r", tries=2, runner=runner, sleep=lambda s: None)
    try:
        fetch(5)
    except g.subprocess.CalledProcessError:
        pass
    else:
        raise AssertionError("最後は例外で guard を落とす (投稿しない側)")


def test_main_passes_hours_and_post_job(monkeypatch, capsys):
    now = datetime.now(timezone.utc)
    recent = (now - g.timedelta(hours=15)).strftime("%Y-%m-%dT%H:%M:%SZ")
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps([run(5, recent, event="schedule")])))
    seen = []
    monkeypatch.setattr(g, "gh_job_conclusions",
                        lambda repo: (lambda rid: seen.append(rid) or {"publish": "success"}))
    assert g.main(["--run-id", "1", "--repo", "o/r", "--hours", "20", "--post-job", "publish"]) == 0
    assert capsys.readouterr().out.strip() == "skip=true"
    assert seen == [5]
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps([run(5, recent, event="schedule")])))
    assert g.main(["--run-id", "1", "--repo", "o/r", "--hours", "12", "--post-job", "publish"]) == 0
    assert capsys.readouterr().out.strip() == "skip=false"


def _guard(wf):
    import yaml
    root = Path(__file__).resolve().parents[2]
    doc = yaml.safe_load((root / ".github" / "workflows" / wf).read_text(encoding="utf-8"))
    return doc["jobs"]["guard"]


def test_workflow_guards_cover_k8_dispatch():
    for wf, extra in (("69-diagram-post.yml", None), ("20-sns-publish.yml", "inputs.asin == ''")):
        guard = _guard(wf)
        cond = guard["if"]
        assert "github.event_name == 'schedule'" in cond, wf
        assert "!inputs.dry_run" in cond and "!inputs.force" in cond, wf
        if extra:
            assert extra in cond, wf
        env = guard["steps"][-1]["env"]
        assert env["HOURS"] == "${{ github.event_name == 'schedule' && '22' || '20' }}", wf
        assert '--hours "$HOURS"' in guard["steps"][-1]["run"], wf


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


def test_schedule_skips_when_k8_dispatch_alive():
    # 12-14 の実例: 前日 11:00 UTC の K8 の回は guard に飛ばされた (post=skipped) が run は success。
    # 予備の schedule が 12-14 02:20 UTC に来たら、K8 が生きているので投稿しない
    at = datetime(2026, 12, 14, 2, 20, tzinfo=timezone.utc)
    runs = [run(2, "2026-12-13T11:00:01Z"), run(1, "2026-12-13T02:35:18Z", event="schedule")]
    assert ids(g.recent_dispatches(runs, 99, 22, at)) == [2]


def test_dispatch_alive_ignores_old_failed_dry_and_schedule():
    at = datetime(2026, 12, 14, 2, 20, tzinfo=timezone.utc)
    runs = [
        run(99, "2026-12-14T02:19:00Z"),                                   # 自分
        run(3, "2026-12-13T11:00:01Z", conclusion="failure"),              # K8 の回が失敗した日は予備が出す
        run(4, "2026-12-13T11:00:01Z", title="SNS Publish (dry-run)"),
        run(5, "2026-12-13T11:00:01Z", event="schedule"),
        run(6, "2026-12-12T11:00:01Z"),                                    # 前の日の K8 の回 (39 時間前)
    ]
    assert g.recent_dispatches(runs, 99, 22, at) == []
    # 0 は見ない (K8 の起動そのものの guard)
    assert g.recent_dispatches([run(2, "2026-12-13T11:00:01Z")], 99, 0, at) == []


def test_main_dispatch_hours_skips_without_job_lookup(monkeypatch, capsys):
    now = datetime.now(timezone.utc)
    recent = (now - g.timedelta(hours=9)).strftime("%Y-%m-%dT%H:%M:%SZ")
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps([run(5, recent)])))
    monkeypatch.setattr(g, "gh_job_conclusions",
                        lambda repo: (lambda rid: {"guard": "success", "post": "skipped"}))
    assert g.main(["--run-id", "1", "--repo", "o/r", "--hours", "22", "--dispatch-hours", "22"]) == 0
    assert capsys.readouterr().out.strip() == "skip=true"
    # dispatch の回 (--dispatch-hours 0) は従来どおり投稿だけを見る
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps([run(5, recent)])))
    assert g.main(["--run-id", "1", "--repo", "o/r", "--hours", "20", "--dispatch-hours", "0"]) == 0
    assert capsys.readouterr().out.strip() == "skip=false"


def test_workflow_schedule_guard_checks_k8_dispatch():
    for wf in ("69-diagram-post.yml", "20-sns-publish.yml"):
        step = _guard(wf)["steps"][-1]
        assert step["env"]["DISPATCH_HOURS"] == "${{ github.event_name == 'schedule' && '22' || '0' }}", wf
        assert '--dispatch-hours "$DISPATCH_HOURS"' in step["run"], wf
