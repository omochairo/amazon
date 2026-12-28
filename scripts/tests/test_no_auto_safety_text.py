"""どの商品にも同じ文になる安全の注意を、自動で足さない (navi-brain#287 E)。

残すのは、その商品に関係する公表済みリコールの案内だけ。
"""
from __future__ import annotations

import json
import pathlib
import re
import shutil
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "tests"))

from test_build_post_price_history_render import _ASIN, _make_article  # noqa: E402


def test_panel_only_shows_recalls():
    src = (ROOT / "hugo/layouts/partials/toy_safety_panel.html").read_text(encoding="utf-8")
    code = re.sub(r"\{\{-? ?/\*.*?\*/ ?-?\}\}", "", src, flags=re.S)
    for word in ("choking", "standards", "誤飲", "安全基準", "caa_recall_child"):
        assert word not in code, word
    # 見出しも枠も、当たるリコールがあるときだけ
    assert code.index("if gt (len $applicable) 0") < code.index("<section")


def _build(root: pathlib.Path, name: str, safety_note: str) -> str:
    article = _make_article()
    article["product"]["name"] = name
    article["narrative"]["safety_note"] = safety_note
    for d in ("articles", "posts", f"data/raw/per_asin/{_ASIN}", "hugo", "scripts"):
        (root / d).mkdir(parents=True)
    (root / "data/raw/amazon.json").write_text('{"items": []}', encoding="utf-8")
    (root / "articles" / f"2026-01-01-{_ASIN}.json").write_text(
        json.dumps(article, ensure_ascii=False), encoding="utf-8")
    (root / "hugo/config.toml").write_text(
        'baseURL = "https://example.com/"\n[params]\n  amazonPartnerTag = "chk01-22"\n', encoding="utf-8")
    shutil.copytree(ROOT / "scripts/templates", root / "scripts/templates")
    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts/build_post.py"), "--src", "articles/", "--dst", "posts/",
         "--raw-amazon", "data/raw/amazon.json", "--per-asin-root", "data/raw/per_asin"],
        cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert proc.returncode == 0, proc.stderr[-2000:]
    (md,) = [p for p in (root / "posts").glob("*.md") if _ASIN in p.name]
    return md.read_text(encoding="utf-8")


def test_magnet_toy_gets_no_stock_warning(tmp_path):
    md = _build(tmp_path, "マグネットブロック 30ピース", "")
    assert "磁石が入っています" not in md
    assert "安全性で気になること" not in md


def test_written_safety_note_is_kept(tmp_path):
    md = _build(tmp_path, "マグネットブロック 30ピース", "音量は大小の2段階で切り替えられます。")
    assert md.count("安全性で気になること") == 1
    assert "音量は大小の2段階で切り替えられます。" in md
