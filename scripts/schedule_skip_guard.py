#!/usr/bin/env python3
"""直近に投稿した run があれば、この回の投稿を飛ばす (amazon-navi-brain#273)。

omochairo の定時起動は 8〜17 時間遅れ、一部は間引かれる (12-10・12-11 の実測)。投稿の時刻を
守るため、69・20 は K8 のタスクから workflow_dispatch で起こし、schedule は K8 が動かなかった
日の予備に残す。同じ日に 2 本出さないよう、両方の向きでこの判定を通す。
- 予備の schedule (--hours 22): 遅れて来たとき、K8 の起動が既に出していれば飛ばす
- K8 の起動 (--hours 12): 予備の schedule が遅れて同じ日の昼に出していれば飛ばす
  (12-11 に 20 の予備が 17 時間遅れの 13:11 JST に投稿し、20:00 の K8 の回と重なりかけた)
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
from datetime import datetime, timedelta, timezone
from typing import Callable

DRY_RUN_MARK = "dry-run"


def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def gh_job_conclusions(repo: str) -> Callable[[int], dict[str, str]]:
    def fetch(run_id: int) -> dict[str, str]:
        out = subprocess.run(["gh", "run", "view", str(run_id), "-R", repo, "--json", "jobs"],
                             capture_output=True, text=True, check=True).stdout
        return {j.get("name"): j.get("conclusion") for j in json.loads(out).get("jobs") or []}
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


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--run-id", type=int, required=True, help="自分の run (github.run_id)")
    ap.add_argument("--repo", required=True, help="owner/name (各 run の投稿ジョブの結果を見る)")
    ap.add_argument("--hours", type=float, default=20.0)
    ap.add_argument("--post-job", default="post", help="投稿するジョブの名前")
    args = ap.parse_args(argv)
    runs = json.load(sys.stdin)
    hits = recent_posts(runs, args.run_id, args.hours, datetime.now(timezone.utc),
                        args.post_job, gh_job_conclusions(args.repo))
    for r in hits:
        print(f"直近の投稿: run {r.get('databaseId')} ({r.get('event')}) {r.get('createdAt')}", file=sys.stderr)
    print(f"skip={'true' if hits else 'false'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
