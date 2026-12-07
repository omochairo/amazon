"""CI の異常を「マーカー付きの issue 1 件」で知らせ、直ったら閉じる (2026-12-07)。

2026-12-06 16:00〜12-07 00:46 UTC、固定日付のテストが期限切れになって main ごと
unit-tests が赤くなり、その間に開いた自動 PR 約 30 本が詰まった (#12707)。main の
赤を誰にも知らせる経路が無く、気づいたのは PR の詰まりからだった。

使うところ:
  - 44-unit-tests.yml: main の run (push / 1 時間ごとの schedule) の結果で
    `--marker main-unit-tests-red`
  - 65-time-bomb-scan.yml: 時計を進めて回したテストの結果で `--marker time-bomb-tests`

動き:
  --status failure  開いている同じマーカーの issue が無ければ作る。あれば何もしない
                    (毎時の赤でコメントを積まない。API を連打しない)
  --status success  開いている同じマーカーの issue があれば、run の URL を添えて閉じる

探すのは `gh issue list --label <label> --state open --json number,body`。search API
は索引が遅れて重複起票の元になるので使わない。採用前に `_marker_issue` で本文の
マーカーを確かめる (#6622)。

public リポジトリなので、本文に入れてよいのは run の URL とテスト名まで。
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _marker_issue import marker_comment, verified_matches  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("ci_alert_issue")

DEFAULT_LABEL = "quality"


def decide(status: str, open_numbers: Sequence[int]) -> Tuple[str, List[int]]:
    """("create" | "close" | "noop", 対象の issue 番号) を返す純粋関数。

    閉じるときは同じマーカーの open を全部閉じる (重複が残って翌週まで開きっぱなしにしない)。
    """
    if status == "failure":
        return ("noop", list(open_numbers[:1])) if open_numbers else ("create", [])
    if status == "success":
        return ("close", list(open_numbers)) if open_numbers else ("noop", [])
    return ("noop", [])  # cancelled / skipped は何も言わない


def build_body(marker: str, body: str, run_url: str) -> str:
    parts = [body.strip()]
    if run_url:
        parts.append("見つけた run: " + run_url)
    parts.append("直ると同じ仕組みがこの issue を自動で閉じる。")
    parts.append(marker_comment(marker))
    return "\n\n".join(parts) + "\n"


def _gh(args: List[str]) -> str:
    try:
        res = subprocess.run(["gh", *args], check=True, capture_output=True, text=True)
    except subprocess.CalledProcessError as e:
        logger.error("gh %s failed: %s", args[0], (e.stderr or "").strip())
        raise
    return res.stdout


def open_marker_issues(repo: str, label: str, marker: str) -> List[int]:
    out = _gh(["issue", "list", "-R", repo, "--state", "open", "--label", label,
               "--limit", "200", "--json", "number,body"])
    items: List[Dict[str, Any]] = json.loads(out or "[]")
    return [i["number"] for i in verified_matches(items, marker)]


def main(argv: Optional[Sequence[str]] = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--repo", default=os.environ.get("REPO"))
    p.add_argument("--marker", required=True)
    p.add_argument("--status", required=True,
                   help="failure / success (それ以外は何もしない)")
    p.add_argument("--title", default="")
    p.add_argument("--body", default="")
    p.add_argument("--body-file", default="")
    p.add_argument("--run-url", default="")
    p.add_argument("--label", default=DEFAULT_LABEL)
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args(argv)
    if not args.repo:
        logger.error("missing --repo or $REPO")
        return 2

    body = args.body
    if args.body_file:
        with open(args.body_file, encoding="utf-8") as f:
            body = f.read()

    numbers = open_marker_issues(args.repo, args.label, args.marker)
    action, targets = decide(args.status, numbers)
    logger.info("marker=%s status=%s open=%s -> %s", args.marker, args.status, numbers, action)
    if args.dry_run or action == "noop":
        return 0
    if action == "create":
        if not args.title:
            logger.error("--title is required to create an issue")
            return 2
        url = _gh(["issue", "create", "-R", args.repo, "--title", args.title,
                   "--label", args.label,
                   "--body", build_body(args.marker, body, args.run_url)]).strip()
        logger.info("created %s", url)
    else:
        comment = "直った。" + (" 確かめた run: " + args.run_url if args.run_url else "")
        for number in targets:
            _gh(["issue", "close", str(number), "-R", args.repo, "--comment", comment])
            logger.info("closed #%s", number)
    return 0


if __name__ == "__main__":
    sys.exit(main())
