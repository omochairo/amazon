"""記事を書く AI に、中古等・消えた楽天/Yahoo の照合を渡さない (build_jules_prompt._matched)。

実例: 2026-06 の記事 B01611HLEE の FAQ に「楽天は中古品で7480円」が残っていた。
"""
from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

import build_jules_prompt as bjp  # noqa: E402

ASIN = "B01611HLEE"


class SkipUsedMatchTest(unittest.TestCase):
    def test_used_and_gone_matches_are_not_given_to_writer(self):
        items = [
            {"matched_asin": ASIN, "title": "【中古】バンチェムズ メガパック", "price": 7480},
            {"matched_asin": ASIN, "title": "バンチェムズ メガパック", "price": 3704,
             "_gone_at": "2026-12-01T00:00:00+00:00"},
            {"matched_asin": ASIN, "title": "バンチェムズ メガパック 400ピース", "price": 3500},
            {"matched_asin": "B0OTHER0001", "title": "別の商品", "price": 1000},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            raw = pathlib.Path(tmp) / "data" / "raw"
            raw.mkdir(parents=True)
            (raw / "rakuten_matched.json").write_text(
                json.dumps({"items": items}, ensure_ascii=False), encoding="utf-8")
            cwd = os.getcwd()
            os.chdir(tmp)
            try:
                got = bjp._matched("data/raw/rakuten_matched.json", ASIN)
            finally:
                os.chdir(cwd)
        self.assertEqual([i["price"] for i in got], [3500])


if __name__ == "__main__":
    unittest.main()
