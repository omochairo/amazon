"""磁石のおもちゃの記事の安全の欄に、誤飲の注意が 1 文だけ出る (2026-12-16)。"""
from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

THIS_DIR = os.path.dirname(os.path.abspath(__file__))
SCRIPTS_DIR = os.path.dirname(THIS_DIR)
for _p in (SCRIPTS_DIR, THIS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import build_post  # noqa: E402
from test_build_post_price_history_render import _ASIN, _make_article  # noqa: E402

NOTE = "磁石が入っています。割れたら使うのをやめ、飲み込んだかもしれないときはすぐ受診してください"
URL = "https://www.kokusen.go.jp/news/data/n-20180419_1.html"


class MagnetToyTest(unittest.TestCase):
    def test_names(self):
        for name in ("PicassoTiles マグネットタイル", "kebo 磁石ブロック", "ピタゴラス BASIC", "MAGFORMERS 30"):
            self.assertTrue(build_post._is_magnet_toy({"product": {"name": name}}), name)
        # 短い名前に語が無くても、正式名にあれば拾う
        self.assertTrue(build_post._is_magnet_toy(
            {"product": {"name": "ひし形", "name_full": "マグフォーマー ひし形 12ピース"}}))

    def test_not_magnet_toys(self):
        for data in ({"product": {"name": "木のつみき"}}, {"product": {"name": None}}, {"product": None}, {},
                     {"product": {"name": "木製キッチン", "features": ["磁石付きの扉"]}},
                     # 検索用に「ピタゴラス」と書き足してあるだけで、磁石は入っていない
                     {"product": {"name": "ブロックコースター", "name_full": "ブロックコースター ピタゴラスイッチ"}},
                     {"product": {"name": "絶壁スライダー", "name_full": "絶壁スライダー ピタゴラス 物理学"}}):
            self.assertFalse(build_post._is_magnet_toy(data), data)


class MagnetNoteRenderTest(unittest.TestCase):
    def _md(self, name: str, safety_note: str) -> str:
        article = _make_article()
        article["product"]["name"] = name
        article["narrative"]["safety_note"] = safety_note
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            for d in ("articles", "posts", f"data/raw/per_asin/{_ASIN}", "hugo", "scripts"):
                (root / d).mkdir(parents=True)
            (root / "data/raw/amazon.json").write_text('{"items": []}', encoding="utf-8")
            (root / "articles" / f"2026-01-01-{_ASIN}.json").write_text(
                json.dumps(article, ensure_ascii=False), encoding="utf-8")
            (root / "hugo/config.toml").write_text(
                'baseURL = "https://example.com/"\n[params]\n  amazonPartnerTag = "chk01-22"\n', encoding="utf-8")
            shutil.copytree(os.path.join(SCRIPTS_DIR, "templates"), root / "scripts/templates")
            proc = subprocess.run(
                [sys.executable, os.path.join(SCRIPTS_DIR, "build_post.py"), "--src", "articles/", "--dst", "posts/",
                 "--raw-amazon", "data/raw/amazon.json", "--per-asin-root", "data/raw/per_asin"],
                cwd=td, capture_output=True, text=True, encoding="utf-8", errors="replace")
            self.assertEqual(proc.returncode, 0, proc.stderr[-2000:])
            md = [p.read_text(encoding="utf-8") for p in (root / "posts").glob("*.md") if _ASIN in p.name]
            self.assertEqual(len(md), 1)
            return md[0]

    def test_note_follows_safety_note(self):
        md = self._md("マグネットブロック 30ピース", "角は丸く仕上げてあります。")
        self.assertEqual(md.count(NOTE), 1)
        self.assertEqual(md.count(URL), 1)
        self.assertLess(md.index("角は丸く仕上げてあります。"), md.index(NOTE))
        # 前の段落とくっつかない
        self.assertRegex(md, r"角は丸く仕上げてあります。\r?\n\r?\n+🧲 ")

    def test_note_without_safety_note(self):
        md = self._md("マグネットブロック 30ピース", "")
        self.assertEqual(md.count("安全性で気になること"), 1)
        self.assertEqual(md.count(NOTE), 1)

    def test_other_toys_unchanged(self):
        self.assertNotIn(NOTE, self._md("木のつみき", "角は丸く仕上げてあります。"))
        self.assertNotIn("安全性で気になること", self._md("木のつみき", ""))


if __name__ == "__main__":
    unittest.main()
