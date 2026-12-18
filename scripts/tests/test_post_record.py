"""navi-brain#279 R2 — 記事投稿の投稿 ID の書き出しが pick_sns_target.py の読み込みと噛み合うこと。"""
from __future__ import annotations

import json
import pathlib
import sys
import tempfile
import unittest
from datetime import datetime, timezone

THIS_DIR = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(THIS_DIR.parent))

import _post_record  # type: ignore[import-not-found]  # noqa: E402
import pick_sns_target as pst  # type: ignore[import-not-found]  # noqa: E402


class PostRecordTest(unittest.TestCase):
    def test_round_trip_with_pick_loader(self):
        with tempfile.TemporaryDirectory() as d:
            path = pathlib.Path(d) / "threads_post.json"
            _post_record.write_post_record(path, "t1", "フック", now=datetime(2026, 12, 18, 2, 0, tzinfo=timezone.utc))
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["text"], "フック")
            self.assertEqual(pst.load_x_post_file(path),
                             {"post_id": "t1", "published_at": "2026-12-18T02:00:00+00:00", "text": "フック"})


if __name__ == "__main__":
    unittest.main()
