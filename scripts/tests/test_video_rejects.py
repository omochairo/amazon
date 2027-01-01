"""別の商品の動画を「関連動画」から外す (video_rejects。navi-brain#309)。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import build_post  # noqa: E402
import video_rejects  # noqa: E402

BAD, GOOD, NEXT = "AAAAAAAAAA1", "BBBBBBBBBB2", "CCCCCCCCCC3"


def _vid(i, form="https://www.youtube.com/watch?v={}"):
    return {"title": f"動画{i}", "url": form.format(i)}


class VideoRejectsTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        path = self.root / "rejects.json"
        path.write_text(json.dumps({"rejected": [{"asin": "B000000001", "id": BAD}]}), encoding="utf-8")
        p = mock.patch.object(video_rejects, "REJECTS_PATH", path)
        p.start()
        self.addCleanup(p.stop)

    def test_drops_every_url_form(self):
        for form in ("https://www.youtube.com/watch?v={}", "https://www.youtube.com/watch?app=desktop&v={}&t=3",
                     "https://youtu.be/{}?si=x", "https://www.youtube.com/shorts/{}", "https://www.youtube.com/embed/{}"):
            self.assertEqual(video_rejects.drop_rejected("b000000001", [_vid(BAD, form), _vid(GOOD)]), [_vid(GOOD)], form)

    def test_same_video_stays_on_other_product(self):
        self.assertEqual(len(video_rejects.drop_rejected("B000000002", [_vid(BAD)])), 1)

    def test_none_and_plain_strings(self):
        self.assertEqual(video_rejects.drop_rejected("B000000001", None), [])
        self.assertEqual(video_rejects.drop_rejected("B000000001", ["x"]), ["x"])

    def _build(self, embeds, raw):
        d = self.root / "per_asin" / "B000000001"
        d.mkdir(parents=True, exist_ok=True)
        (d / "youtube.json").write_text(json.dumps({"items": raw}), encoding="utf-8")
        data = {"product": {"asin": "B000000001"}, "youtube_embeds": embeds}
        build_post._fallback_youtube_embeds(data, self.root / "per_asin")
        return [video_rejects.video_id(v) for v in data["youtube_embeds"]]

    def test_build_keeps_the_rest_of_the_article_videos(self):
        self.assertEqual(self._build([_vid(BAD), _vid(GOOD)], [_vid(NEXT)]), [GOOD])

    def test_build_falls_back_without_the_rejected_one(self):
        self.assertEqual(self._build([_vid(BAD)], [_vid(BAD), _vid(NEXT)]), [NEXT])
        self.assertEqual(self._build([_vid(BAD)], [_vid(BAD)]), [])


class RejectsFileTest(unittest.TestCase):
    def test_rows_are_usable(self):
        rows = json.loads(video_rejects.REJECTS_PATH.read_text(encoding="utf-8"))["rejected"]
        self.assertTrue(rows)
        for r in rows:
            self.assertRegex(r["asin"], r"^[A-Z0-9]{10}$")
            self.assertRegex(r["id"], r"^[\w-]{11}$")
            self.assertIn(r["reason"], ("別の商品", "ピース数の違う品"))
        keys = [(r["asin"], r["id"]) for r in rows]
        self.assertEqual(len(keys), len(set(keys)))


if __name__ == "__main__":
    unittest.main()
