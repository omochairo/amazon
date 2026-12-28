"""#5120 追補: price-history-block が実際に生成 markdown で1行に収まること、
観測点テーブル (<details>) と、値動き・在庫切れごとの出し分けが build_post.main() の
エンドツーエンド経路で正しく組み立つことを確認する。文や座標の細かい決まりは
test_price_chart.py。

price-history-block はインライン HTML としてテンプレに埋め込まれているため、
改行が混ざるとブロックの外側 (markdown の地の文パーサ) に解釈されてしまい
描画が壊れる。ここでは _attach_price_history / _build_price_history_spark の
単体テストでは検出できない「Jinja レンダリング後の実際の1行性」を、
test_build_post_manifest.py と同じ subprocess 経由の smoke test で検証する。
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

THIS_DIR = pathlib.Path(__file__).resolve().parent
REPO_ROOT = THIS_DIR.parent.parent  # amazon-clone/
SCRIPTS_DIR = REPO_ROOT / "scripts"


def _rec(days_ago: int, price: int) -> dict:
    ts = (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat()
    return {"ts": ts, "source": "amazon", "price": price, "availability": None}


_ASIN = "B0TEST00002"


def _make_article() -> dict:
    return {
        "slug": "2026-01-01-B0TEST00002",
        "title": "テスト商品2 (B0TEST00002)",
        "product": {
            "asin": _ASIN,
            "brand": "Test",
            "name": "テスト商品2",
            "best_price": 1900,
            "best_platform": "amazon",
            # post.md.j2 の price-card が product.prices.amazon.* に直接アクセス
            # するため、最小限のスキーマを満たす (テンプレレンダリングを実際に
            # 通す必要があるのは #5120 の1行性検証がレンダリング後の markdown を
            # 見るため)。
            "prices": {
                "amazon": {
                    "price": 1900,
                    "url": "https://www.amazon.co.jp/dp/B0TEST00002",
                    "availability": "在庫あり。",
                    "discontinued": False,
                    "savings_percentage": 0,
                    "loyalty_points": 0,
                    "free_shipping": False,
                    "search_url": None,
                },
            },
        },
        "narrative": {"lead": "", "why_this_product": "", "gift_appeal": "",
                      "daily_use": "", "safety_note": "", "closing": ""},
        "persona_fit": {},
        "faq": [],
        "keywords": [],
    }


class _RenderFixtureMixin:
    """build_post.py をサブプロセスで実走し、生成 markdown の price-history-block
    文字列 (対応する </div> まで) を取り出す共通ヘルパー。
    """

    def _run_and_extract_block(self, recs: list[dict], latest_items: dict | None) -> str:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        tmp_path = pathlib.Path(tmp.name)
        src = tmp_path / "articles"
        dst = tmp_path / "posts"
        src.mkdir()
        dst.mkdir()
        data_dir = tmp_path / "data"
        data_dir.mkdir()
        per_asin_root = data_dir / "raw" / "per_asin"
        per_asin_root.mkdir(parents=True)
        (per_asin_root / _ASIN).mkdir()
        raw = data_dir / "raw"
        (raw / "amazon.json").write_text('{"items": []}', encoding="utf-8")
        (src / "2026-01-01-B0TEST00002.json").write_text(
            json.dumps(_make_article(), ensure_ascii=False), encoding="utf-8"
        )

        price_history_root = data_dir / "price_history"
        price_history_root.mkdir(parents=True)
        with open(price_history_root / f"{_ASIN}.jsonl", "w", encoding="utf-8") as f:
            for r in recs:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")

        price_watch_dir = data_dir / "price_watch"
        price_watch_dir.mkdir(parents=True)
        (price_watch_dir / "history").mkdir()
        if latest_items is not None:
            (price_watch_dir / "latest.json").write_text(
                json.dumps({"generated_at": "2026-08-13T00:00:00+00:00",
                            "items": latest_items,
                            "source": "creators-api", "stats": {}}, ensure_ascii=False),
                encoding="utf-8",
            )

        cfg_dir = tmp_path / "hugo"
        cfg_dir.mkdir()
        (cfg_dir / "config.toml").write_text(
            'baseURL = "https://example.com/"\n'
            "[params]\n"
            '  amazonPartnerTag = "chk01-22"\n',
            encoding="utf-8",
        )
        (tmp_path / "scripts").mkdir(exist_ok=True)
        shutil.copytree(SCRIPTS_DIR / "templates", tmp_path / "scripts" / "templates")

        env = os.environ.copy()
        env.pop("GITHUB_STEP_SUMMARY", None)
        cmd = [
            sys.executable, str(SCRIPTS_DIR / "build_post.py"),
            "--src", str(src) + os.sep,
            "--dst", str(dst) + os.sep,
            "--raw-amazon", str(data_dir / "raw" / "amazon.json"),
            "--per-asin-root", str(data_dir / "raw" / "per_asin"),
        ]
        proc = subprocess.run(
            cmd, cwd=str(tmp_path), env=env,
            capture_output=True, text=True, encoding="utf-8",
        )
        self.assertEqual(proc.returncode, 0, msg=f"stdout={proc.stdout}\nstderr={proc.stderr}")

        out_files = list(dst.glob("*.md"))
        self.assertEqual(len(out_files), 1, msg=f"dst listing: {list(dst.iterdir())}")
        content = out_files[0].read_text(encoding="utf-8")

        start = content.find('<div class="price-history-block ')
        self.assertNotEqual(start, -1, msg="price-history-block not rendered")

        # ブロック全体 (対応する閉じタグ </div> まで) を1行に収める。内部に
        # <div class="price-history-label"> が1つネストしているので、単純に
        # 最初の "</div>" では止まらず、開閉タグ数を数えて対応する終端を探す。
        depth = 0
        end = -1
        for m in re.finditer(r"<div\b|</div>", content[start:]):
            depth += -1 if m.group() == "</div>" else 1
            if depth == 0:
                end = start + m.end()
                break
        self.assertNotEqual(end, -1, msg="could not find matching closing </div>")
        block = content[start:end]
        self.assertNotIn("\n", block, msg=f"price-history-block spans multiple lines:\n{block}")
        return block


class PriceHistoryBlockRenderTest(_RenderFixtureMixin, unittest.TestCase):
    def test_changes_draw_a_chart_with_keepa_on_the_back(self):
        recs = [_rec(25, 1680), _rec(20, 1750), _rec(5, 1900), _rec(0, 1900)]
        today = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")
        block = self._run_and_extract_block(recs, {_ASIN: {"p": 1900, "ts": today}})

        self.assertIn("pc--flip", block)
        self.assertRegex(block, r'id="pc-own" value="own" checked')      # 初めは当サイトの記録
        self.assertIn("graph.keepa.com/pricehistory.png", block)
        self.assertIn("この 25 日でいちばん高い値段です", block)
        self.assertIn("<polyline", block)
        self.assertIn("当サイトが毎日確かめ", block)

        # 観測点テーブル: <details> の中に古い順で全4行。グラフをなぞる表示もこの表を読む
        self.assertIn("値段の記録を表で見る（4 件）", block)
        rows = re.findall(r"<tr><td>([\d-]+)</td><td>¥([\d,]+)</td></tr>",
                          block[block.index('<details class="price-history-table">'):])
        self.assertEqual([r[1] for r in rows], ["1,680", "1,750", "1,900", "1,900"])
        self.assertEqual([r[0] for r in rows], sorted(r[0] for r in rows))
        self.assertIn('<th scope="col">日付</th>', block)
        self.assertIn('<th scope="col">価格</th>', block)

    def test_no_change_is_one_sentence(self):
        recs = [_rec(20, 1500), _rec(10, 1500), _rec(0, 1500)]
        today = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")
        block = self._run_and_extract_block(recs, {_ASIN: {"p": 1500, "ts": today}})
        self.assertIn("pc--flat", block)
        self.assertIn("この 20 日、Amazon の値段は 1,500 円のまま動いていません", block)
        self.assertNotIn("<polyline", block)
        self.assertNotIn("pc-switch", block)

    def test_short_record_shows_keepa_first(self):
        block = self._run_and_extract_block([_rec(3, 1500), _rec(0, 1600)], None)
        self.assertIn("pc--keepa", block)
        self.assertIn("graph.keepa.com/pricehistory.png", block)
        self.assertNotIn("pc-switch", block)

    def test_weekly_record_says_weekly(self):
        block = self._run_and_extract_block([_rec(20, 1000), _rec(10, 1100), _rec(0, 1200)], None)
        self.assertIn("およそ週 1 回", block)
        self.assertNotIn("毎日", block)

    def test_duplicate_date_price_rows_are_deduped_in_rendered_table(self):
        # 週次/日次2レーンが同じ日に同じ価格を別時刻で記録した状態を模す (5日前の行を2つ)
        recs = [_rec(20, 1000), _rec(5, 1200), _rec(5, 1200), _rec(0, 1300)]
        block = self._run_and_extract_block(recs, None)
        self.assertIn("値段の記録を表で見る（3 件）", block)
        self.assertEqual(len(re.findall(r"<tr><td>([\d-]+)</td><td>¥([\d,]+)</td></tr>", block)), 3)


def _oos_rec(days_ago: int, message: str = "現在在庫切れです。") -> dict:
    ts = (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat()
    return {"ts": ts, "source": "amazon", "price": None, "availability": message}


class OutOfStockRenderTest(_RenderFixtureMixin, unittest.TestCase):
    """#5130 項目2/3: 在庫切れ期間が実際の markdown で区別されて出ること。"""

    def test_trailing_out_of_stock_is_told_honestly(self):
        recs = [_rec(25, 1680), _rec(20, 1750), _rec(6, 1900), _oos_rec(1)]
        today = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")
        block = self._run_and_extract_block(recs, {_ASIN: {"ts": today}})
        self.assertIn("いまは在庫切れです。最後の値段は 1,900 円", block)
        self.assertNotIn("いちばん安い値段です", block)
        self.assertNotIn("pc-mark--now", block)
        self.assertIn('class="pc-oos"', block)
        self.assertIn("在庫切れの期間", block)
        self.assertIn("値段の記録を表で見る（3 件）", block)       # 表は値段の表なので在庫切れの行は出さない

    def test_interior_out_of_stock_is_a_band(self):
        recs = [_rec(25, 1680), _oos_rec(20), _rec(12, 1750), _rec(0, 1900)]
        today = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")
        block = self._run_and_extract_block(recs, {_ASIN: {"p": 1900, "ts": today}})
        self.assertEqual(block.count('class="pc-oos"'), 1)
        self.assertIn("pc-mark--now", block)

    def test_no_band_without_out_of_stock(self):
        recs = [_rec(25, 1680), _rec(20, 1750), _rec(5, 1900), _rec(0, 1900)]
        today = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")
        block = self._run_and_extract_block(recs, {_ASIN: {"p": 1900, "ts": today}})
        self.assertNotIn("在庫切れ", block)


if __name__ == "__main__":
    unittest.main()
