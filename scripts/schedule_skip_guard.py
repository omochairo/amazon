#!/usr/bin/env python3
"""直近に投稿した run があれば、この回の投稿を飛ばす (amazon-navi-brain#273)。

omochairo の定時起動は 8〜17 時間遅れ、一部は間引かれる (12-10・12-11 の実測)。投稿の時刻を
守るため、69・20 は K8 のタスクから workflow_dispatch で起こし、schedule は K8 が動かなかった
日の予備に残す。同じ日に 2 本出さないよう、両方の向きでこの判定を通す。
- 予備の schedule (--hours 22): 遅れて来たとき、K8 の起動が既に出していれば飛ばす
- K8 の起動 (--hours 20): 予備の schedule が遅れて出した後なら飛ばす
  (12-11 に 20 の予備が 17 時間遅れの 13:11 JST に投稿し、20:00 の K8 の回と重なりかけた)
  K8 の起動は毎日同じ時刻なので、前の日の K8 の回 (24 時間前) では飛ばない
- 予備の schedule は、さらに K8 の起動 (dispatch) が直近 --dispatch-hours 時間 (22) に success で
  終わっていれば、投稿の有無を問わず飛ばす。K8 が動いている間は予備が投稿しない
  (12-11〜12-14 の実測: 予備が前日の投稿から 22 時間を過ぎて先に投稿し、K8 の回が毎日 guard に
  飛ばされていた。20 は 11〜13 時 JST、69 は 2〜3 時 JST に出ていた)
  K8 の回が失敗した日 (run が failure) は数えないので、予備が出す
投稿のジョブが success でも候補なしで出さなかった回は投稿と数える (出さない側に倒れるだけ)。
人が force=true で起動した回は判定しない (ワークフロー側の if)。

標準入力: `gh run list --json databaseId,createdAt,conclusion,displayTitle,event` の JSON
出力: GitHub Actions の output 形式 `skip=true` / `skip=false` (1 行)

飛ばす条件: 自分以外の run で、conclusion が success、作られたのが --hours 時間以内、
題に "dry-run" を含まない (69・20 の run-name が dry-run の回に付ける) ものが 1 本でもある。
- 失敗した run は数えない (K8 の起動が投稿に失敗した日は、予備の schedule が出す)
- 投稿のジョブ (--post-job) が success だった run だけ数える (schedule も dispatch も)。
  guard に飛ばされた回 (投稿していないのに success) を数えると、翌日の回まで連鎖して飛ぶ
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from typing import Callable

DRY_RUN_MARK = "dry-run"


def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def gh_job_conclusions(repo: str, tries: int = 3, wait_s: float = 10.0,
                       runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
                       sleep: Callable[[float], None] = time.sleep) -> Callable[[int], dict[str, str]]:
    """run のジョブ名 -> conclusion。K8 の起動 (投稿の主経路) も通るので、gh の一時的な失敗は
    tries 回まで待ってやり直す (窓の中の run は 1〜3 本なので、最悪でも 1 分台で guard の 5 分に収まる)。"""
    def fetch(run_id: int) -> dict[str, str]:
        for i in range(tries):
            try:
                out = runner(["gh", "run", "view", str(run_id), "-R", repo, "--json", "jobs"],
                             capture_output=True, text=True, check=True).stdout
                return {j.get("name"): j.get("conclusion") for j in json.loads(out).get("jobs") or []}
            except (subprocess.CalledProcessError, json.JSONDecodeError):
                if i == tries - 1:
                    raise
                sleep(wait_s)
        return {}
    return fetch


def recent_posts(runs: list[dict], run_id: int, hours: float, now: datetime,
                 post_job: str = "post",
                 job_conclusions: Callable[[int], dict[str, str]] | None = None) -> list[dict]:
    cutoff = now - timedelta(hours=hours)
    out = []
    for r in runs:
        rid = int(r.get("databaseId") or 0)
        if rid == run_id:
            continue
        if r.get("conclusion") != "success":
            continue
        if DRY_RUN_MARK in (r.get("displayTitle") or ""):
            continue
        ts = r.get("createdAt")
        if not ts or _parse(ts) < cutoff:
            continue
        if job_conclusions is None or job_conclusions(rid).get(post_job) != "success":
            continue
        out.append(r)
    return out


def recent_dispatches(runs: list[dict], run_id: int, hours: float, now: datetime) -> list[dict]:
    """K8 の起動が生きている印: 自分以外の dispatch の run で、success で終わり、dry-run でなく、
    hours 時間以内に作られたもの。投稿したか (guard に飛ばされたか) は問わない。"""
    if hours <= 0:
        return []
    cutoff = now - timedelta(hours=hours)
    out = []
    for r in runs:
        if int(r.get("databaseId") or 0) == run_id or r.get("event") != "workflow_dispatch":
            continue
        if r.get("conclusion") != "success" or DRY_RUN_MARK in (r.get("displayTitle") or ""):
            continue
        ts = r.get("createdAt")
        if ts and _parse(ts) >= cutoff:
            out.append(r)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--run-id", type=int, required=True, help="自分の run (github.run_id)")
    ap.add_argument("--repo", required=True, help="owner/name (各 run の投稿ジョブの結果を見る)")
    ap.add_argument("--hours", type=float, default=20.0)
    ap.add_argument("--post-job", default="post", help="投稿するジョブの名前")
    ap.add_argument("--dispatch-hours", type=float, default=0.0,
                    help="この時間内に K8 の起動 (dispatch) が success で終わっていれば飛ばす (0 で見ない。予備の schedule 用)")
    args = ap.parse_args(argv)
    runs = json.load(sys.stdin)
    now = datetime.now(timezone.utc)
    alive = recent_dispatches(runs, args.run_id, args.dispatch_hours, now)
    if alive:
        r = alive[0]
        print(f"K8 の起動あり: run {r.get('databaseId')} {r.get('createdAt')}", file=sys.stderr)
        print("skip=true")
        return 0
    hits = recent_posts(runs, args.run_id, args.hours, now,
                        args.post_job, gh_job_conclusions(args.repo))
    for r in hits:
        print(f"直近の投稿: run {r.get('databaseId')} ({r.get('event')}) {r.get('createdAt')}", file=sys.stderr)
    print(f"skip={'true' if hits else 'false'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
