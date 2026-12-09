"""open_analytics_digest.py

A レーン opener 群が `ANALYTICS_DIGEST` に積んだ検出 (A-1〜A-5 / A-7) を、
**週 1 本のまとめ Issue** として立てる。仕組みと理由は `_analytics_digest.py`。

- ラベル: quality,analytics,observation (opener の重複判定は
  label:quality label:analytics で引くので、この 2 つは外せない。
  `todo` は付けない — 観測週の写しで、人の作業一覧ではないため)
- 先頭の期限マーカーは、載せた項目の期限のうち最も早い日
- 本文が GitHub の上限 (65,536 文字) を超えそうなときだけ、複数本に分ける
"""
from __future__ import annotations

import argparse
import datetime as dt
import html
import logging
import os
import re
import subprocess
import sys
from collections import Counter

from scripts._analytics_digest import ITEM_SEPARATOR, read_items
from scripts._analytics_issue_expiry import DEFAULT_TTL_DAYS, MARKER_PREFIX, find_expiry

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("open_analytics_digest")

LABELS = "quality,analytics,observation"
# GitHub の本文上限は 65,536 文字。見出しと区切りのぶんを残す
MAX_BODY_CHARS = 60_000

KIND_NOTES = {
    "A-1": "表示はあるのにクリック率が低いページ",
    "A-2": "順位 11〜20 位で、1 ページ目に届きそうなページ",
    "A-3": "1 つの検索語に自サイトの複数ページが出て、表示を奪い合っている",
    "A-4": "滞在・回遊が落ちたページ",
    "A-5": "内部リンクから辿れないページ",
    "A-7": "検索の意図 (調べもの寄り / 買い物寄り) の判定",
}

_KIND_RE = re.compile(r"^\[(A-\d+)\]")


def kind_of(title: str) -> str:
    m = _KIND_RE.match(title or "")
    return m.group(1) if m else "その他"


def digest_expiry(items: list[dict], *, today: dt.date) -> dt.date:
    """載せた項目の期限のうち最も早い日。どれにも無ければ今日 + 既定の日数。"""
    dates = [d for it in items if (d := find_expiry(it["body"])) is not None]
    return min(dates) if dates else today + dt.timedelta(days=DEFAULT_TTL_DAYS)


def render_item(item: dict) -> str:
    return "\n".join([
        ITEM_SEPARATOR,
        "<details>",
        # 題には検索語が入る。< や & を HTML として解釈させない
        f"<summary>{html.escape(item['title'])}</summary>",
        "",
        item["body"],
        "",
        "</details>",
        "",
    ])


def chunk_items(items: list[dict], limit: int = MAX_BODY_CHARS) -> list[list[dict]]:
    """本文が limit 文字に収まるように、積んだ順のまま束に分ける。"""
    chunks: list[list[dict]] = []
    cur: list[dict] = []
    size = 0
    for it in items:
        n = len(render_item(it))
        if cur and size + n > limit:
            chunks.append(cur)
            cur, size = [], 0
        cur.append(it)
        size += n
    if cur:
        chunks.append(cur)
    return chunks


def render_body(items: list[dict], *, expiry: dt.date) -> str:
    counts = Counter(kind_of(it["title"]) for it in items)
    rows = [
        f"| {k} | {KIND_NOTES.get(k, '')} | {counts[k]} |"
        for k in sorted(counts)
    ]
    head = [
        f"<!-- {MARKER_PREFIX}{expiry.isoformat()} -->",
        "親 epic: #1356 (E1: GSC/GA4 駆動の自動最適化ループ)",
        "",
        "週次の GSC 集計 (17-analytics-report) が今週見つけたものを 1 本にまとめた"
        "観測の写し。**優先タスクではない。** 手を付けるものがあれば、期限マーカーを"
        "持たない別 Issue に切り出すこと。",
        "",
        "| 種類 | 意味 | 件数 |",
        "|---|---|---:|",
        *rows,
        "",
        "## 自動運用",
        "",
        "- 各項目の重複防止マーカーはこの本文に入っている。この Issue が open の間、"
        "載っている URL・検索語は翌週も起票しない",
        f"- **有効期限 {expiry.isoformat()}** — 過ぎると `close_expired_analytics_issues.py` "
        "が自動 close し、まだ検出され続けているものは次の run が最新の数値で立て直す",
        "- 仕分けて「作業なし」にするなら `wontfix` を付けて閉じる。載っている全項目が "
        "28 日間起票されなくなる",
        "",
        "## 項目",
        "",
    ]
    return "\n".join(head) + "\n" + "\n".join(render_item(it) for it in items)


def render_title(items: list[dict], *, today: dt.date, part: int, parts: int) -> str:
    counts = Counter(kind_of(it["title"]) for it in items)
    breakdown = "・".join(f"{k} {counts[k]}" for k in sorted(counts))
    suffix = f" [{part}/{parts}]" if parts > 1 else ""
    return f"[A] 検索データの週次所見 {today.isoformat()}（{len(items)} 件: {breakdown}）{suffix}"


def create_issue(repo: str, title: str, body: str) -> str:
    res = subprocess.run(
        ["gh", "issue", "create", "-R", repo,
         "--title", title, "--label", LABELS, "--body", body],
        check=True, capture_output=True, text=True,
    )
    return res.stdout.strip()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--repo", default=os.environ.get("REPO"))
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args(argv)

    if not args.repo:
        logger.error("missing --repo or $REPO")
        return 2

    items = read_items()
    if not items:
        logger.info("nothing queued for the digest — exiting")
        return 0

    today = dt.date.today()
    chunks = chunk_items(items)
    failed = 0
    for i, chunk in enumerate(chunks, start=1):
        title = render_title(chunk, today=today, part=i, parts=len(chunks))
        body = render_body(chunk, expiry=digest_expiry(chunk, today=today))
        if args.dry_run:
            logger.info("would create 1 digest Issue (%d item(s), %d chars)",
                        len(chunk), len(body))
            continue
        try:
            url = create_issue(args.repo, title, body)
        except subprocess.CalledProcessError as e:
            # 1 本が落ちても残りの束は立てる。失敗は最後に非ゼロで知らせる
            logger.error("failed to create digest part %d/%d: %s", i, len(chunks),
                         (e.stderr or "").strip()[:200])
            failed += 1
            continue
        logger.info("created digest: %s (%d item(s))", url, len(chunk))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
