#!/usr/bin/env python3
"""会話のあった Threads 投稿と無かった投稿の反応を比べる (navi-brain#140 の記録から)。

fetch_engagement_metrics.py が private の amazon-navi-brain#140 にコメントで残す JSON
(`<!-- engagement-metrics-json ... -->`) を読み、Threads の投稿を 3 群に分けて、
表示・いいねの件数と中央値を出す。

  会話成立      相手の返信があり、こちらも相手に返した
  相手の返信だけ 相手の返信はあるが、こちらは返していない
  返信なし      相手の返信が無い

同じ投稿・同じ測定 (3 日後 / 7 日後) が複数あれば最後のものを使う。conversation を
持たない古い記録 (この集計を入れる前のもの) は数えない。

🚨 出力には反応の実数が入る。**public の Actions では回さない**。手元か private の
   出力先で使う (omochairo/amazon の CLAUDE.md「GSC / GA4 の実数値…を書かない」と同じ扱い)。

使い方 (手元):
    gh issue view 140 -R omochairo/amazon-navi-brain --json comments > /tmp/c140.json
    python scripts/summarize_conversation_effect.py /tmp/c140.json
    python scripts/summarize_conversation_effect.py /tmp/c140.json --category daily
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:  # noqa: BLE001
    pass

_BLOCK = re.compile(r"<!-- engagement-metrics-json\s*(\{.*?\})\s*-->", re.S)

GROUPS = ("会話成立", "相手の返信だけ", "返信なし")


def iter_blocks(text: str):
    for m in _BLOCK.finditer(text):
        try:
            data = json.loads(m.group(1))
        except ValueError:
            continue
        if isinstance(data, dict):
            yield data


def load_bodies(path: Path) -> list[str]:
    """`gh issue view --json comments` の出力か、コメント本文をそのまま並べたテキスト。"""
    raw = path.read_text(encoding="utf-8")
    try:
        data = json.loads(raw)
    except ValueError:
        return [raw]
    comments = data.get("comments") if isinstance(data, dict) else data
    if not isinstance(comments, list):
        return [raw]
    return [str(c.get("body") or "") for c in comments if isinstance(c, dict)]


def group_of(conv: dict) -> str:
    if conv.get("other_replies", 0) > 0 and conv.get("own_replies", 0) > 0:
        return "会話成立"
    if conv.get("other_replies", 0) > 0:
        return "相手の返信だけ"
    return "返信なし"


def collect(bodies: list[str], category: str = "") -> dict[int, dict[str, list[dict]]]:
    """days_ago -> 群 -> metrics の一覧。"""
    latest: dict[tuple[str, int], dict] = {}
    for body in bodies:
        for block in iter_blocks(body):
            days = block.get("days_ago", 3)
            days = days if isinstance(days, int) else 3
            for rec in block.get("records") or []:
                if not isinstance(rec, dict) or rec.get("channel") != "Threads":
                    continue
                if category and rec.get("category") != category:
                    continue
                if not isinstance(rec.get("conversation"), dict) or not isinstance(rec.get("metrics"), dict):
                    continue
                latest[(str(rec.get("post_id")), days)] = rec
    out: dict[int, dict[str, list[dict]]] = {}
    for (_, days), rec in latest.items():
        out.setdefault(days, {g: [] for g in GROUPS})[group_of(rec["conversation"])].append(rec["metrics"])
    return out


def _median(values: list) -> str:
    nums = [v for v in values if isinstance(v, (int, float))]
    if not nums:
        return "-"
    m = statistics.median(nums)
    return str(int(m)) if float(m).is_integer() else f"{m:.1f}"


def render(summary: dict[int, dict[str, list[dict]]]) -> str:
    if not summary:
        return "会話の数を持つ記録がまだありません。"
    lines = []
    for days in sorted(summary):
        lines += [
            f"## 配信 {days} 日後",
            "",
            "| 群 | 件数 | 表示の中央値 | いいねの中央値 |",
            "|---|---:|---:|---:|",
        ]
        for g in GROUPS:
            ms = summary[days][g]
            lines.append(
                f"| {g} | {len(ms)} | {_median([m.get('表示') for m in ms])} | "
                f"{_median([m.get('いいね') for m in ms])} |"
            )
        lines.append("")
    lines.append("件数が少ない群の中央値は当てにならない。相手の返信は伸びた投稿に付きやすい"
                 "（逆の因果）ので、差があっても会話の効果とは言い切れない。")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("path", type=Path, help="gh issue view --json comments の出力")
    ap.add_argument("--category", default="", help="種別で絞る (例: daily / news)")
    args = ap.parse_args(argv)
    print(render(collect(load_bodies(args.path), args.category)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
