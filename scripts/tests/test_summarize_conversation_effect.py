"""summarize_conversation_effect のテスト (#140 の JSON を会話の有無で分けて数える)。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import summarize_conversation_effect as sce  # noqa: E402


def _block(days, records):
    payload = {"target_date": "2026-12-01", "records": records}
    if days is not None:
        payload["days_ago"] = days
    return "表\n<!-- engagement-metrics-json\n" + json.dumps(payload, ensure_ascii=False) + "\n-->\n"


def _rec(pid, views, other, own, channel="Threads", category="daily"):
    return {"channel": channel, "post_id": pid, "category": category, "metrics": {"表示": views, "いいね": 1},
            "conversation": {"other_replies": other, "own_replies": own}}


def test_groups_latest_measurement_and_skips_old_records(tmp_path: Path):
    bodies = [
        _block(None, [_rec("a", 100, 1, 1), {"channel": "Threads", "post_id": "old", "metrics": {"表示": 9}}]),
        _block(3, [_rec("a", 120, 1, 1), _rec("b", 50, 2, 0), _rec("c", 10, 0, 0),
                   _rec("x", 999, 0, 0, channel="X")]),
        _block(7, [_rec("a", 300, 1, 1)]),
    ]
    path = tmp_path / "c.json"
    path.write_text(json.dumps({"comments": [{"body": b} for b in bodies]}, ensure_ascii=False), encoding="utf-8")
    summary = sce.collect(sce.load_bodies(path))
    assert [m["表示"] for m in summary[3]["会話成立"]] == [120]  # 同じ投稿・同じ測定は最後のもの
    assert [m["表示"] for m in summary[3]["相手の返信だけ"]] == [50]
    assert [m["表示"] for m in summary[3]["返信なし"]] == [10]
    assert [m["表示"] for m in summary[7]["会話成立"]] == [300]
    text = sce.render(summary)
    assert "| 会話成立 | 1 | 120 | 1 |" in text
    assert "999" not in text


def test_category_filter_and_empty(tmp_path: Path):
    path = tmp_path / "c.txt"
    path.write_text(_block(3, [_rec("a", 5, 0, 0, category="news")]), encoding="utf-8")
    assert sce.collect(sce.load_bodies(path), "daily") == {}
    assert "まだありません" in sce.render({})
