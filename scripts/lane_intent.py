#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""売れ筋・需要から候補に入った新しい商品を覚えておく (navi-brain#301)。

記事レーンの候補の窓 (amazon.json・ranking_pool.json) は毎日入れ替わる。出典の収集を待っている間に
窓から落ちた商品は、出典が揃っても「なぜ選んだか」が分からず、ほかの在庫と同じ扱いになっていた。
窓に居るうちに ASIN と選び方を控え、窓から落ちた後も先に回せるようにする。

古い商品は控えない (先に回す理由が無い)。新しいかどうかは出典の数の規則と同じ
``source_rules.is_new_product``。置き場は記事レーンの状態フォルダ (リポジトリには置かない)。
"""
from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path

from source_rules import is_new_product

FILE_NAME = "intent_seen.json"
KEEP_DAYS = 120
POOLS = ("ranking-sniper", "demand")


def _load(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def window(root=".") -> dict:
    """今の窓に居る、売れ筋・需要の新しい商品。{ASIN: 選び方}。両方に居れば売れ筋。"""
    out = {}
    raw = _load(Path(root) / "data/raw/amazon.json")
    for i in (raw.get("items") or []) if isinstance(raw, dict) else []:
        if isinstance(i, dict) and i.get("lane") == "demand" and is_new_product(i.get("asin")):
            out[i["asin"]] = "demand"
    pool = _load(Path(root) / "data/raw/ranking_pool.json")
    for a in (pool.get("asins") or []) if isinstance(pool, dict) else []:
        if is_new_product(a):
            out[a] = "ranking-sniper"
    return out


def load(state_dir) -> dict:
    """{ASIN: {"pool": 選び方, "seen": 最後に窓に居た日}}。壊れていれば空。"""
    d = _load(Path(state_dir) / FILE_NAME)
    return {a: e for a, e in d.items()
            if isinstance(e, dict) and e.get("pool") in POOLS and isinstance(e.get("seen"), str)
            } if isinstance(d, dict) else {}


def update(state_dir, today: dt.date, root=".", save=True) -> dict:
    """今の窓を足して返す。KEEP_DAYS 日見ていない商品は消す。save=False なら書かない (試運転)。"""
    seen = load(state_dir)
    for a, pool in window(root).items():
        seen[a] = {"pool": pool, "seen": today.isoformat()}
    oldest = (today - dt.timedelta(days=KEEP_DAYS)).isoformat()
    seen = {a: e for a, e in seen.items() if e["seen"] >= oldest}
    if save:
        path = Path(state_dir) / FILE_NAME
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(seen, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
        os.replace(tmp, path)
    return seen
