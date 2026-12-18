"""記事投稿の投稿 ID を記録用に書き出す (navi-brain#279 R2)。

notify_threads.py / notify_bluesky.py が --record-post で書き、pick_sns_target.py --post-file が
sns_published.json の threads_posts / bluesky_posts に取り込み、fetch_engagement_metrics.py が
反応を測る。X は notify_buffer.py の write_x_post_record (同じ形) が書く。
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path


def write_post_record(path: Path, post_id: str, text: str, now: datetime | None = None) -> None:
    """投稿した時刻を配信時刻として {post_id, published_at, text} を書く。"""
    at = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
    path.write_text(
        json.dumps({"post_id": post_id, "published_at": at, "text": text}, ensure_ascii=False),
        encoding="utf-8",
    )
