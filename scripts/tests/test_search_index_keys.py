"""検索の対象キーと search.json の出力がずれないこと (#12424)。

search.json に .Summary (ページ上部の HTML 丸写し) を戻すと、1 ファイルで
約 50 MiB 増え、検索 1 回の待ち時間も 10 倍以上になる。
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / "hugo" / "layouts" / "_default" / "index.searchindex.json"
CONFIG = ROOT / "hugo" / "config.toml"
FASTSEARCH = ROOT / "hugo" / "assets" / "js" / "fastsearch.js"


def _emitted_fields() -> set[str]:
    text = re.sub(r"{{-? */[*].*?[*]/ *-?}}", "", TEMPLATE.read_text(encoding="utf-8"), flags=re.S)
    return set(re.findall(r'^ *"([a-z0-9_]+)" +', text, flags=re.M))


def _key_lists() -> list[list[str]]:
    section = CONFIG.read_text(encoding="utf-8").split("[params.fuseOpts]", 1)[1]
    lists = [re.search(r"^ *keys = \[(.*?)\]", section, flags=re.M).group(1)]
    lists += re.findall(r"keys: [^\[]*\[(.*?)\]", FASTSEARCH.read_text(encoding="utf-8"))
    return [re.findall(r"[\"']([a-z0-9_]+)[\"']", x) for x in lists]


def test_summary_is_not_emitted():
    fields = _emitted_fields()
    assert {"title", "content", "permalink"} <= fields
    assert "summary" not in fields


def test_search_keys_exist_in_index():
    lists = _key_lists()
    assert len(lists) == 3
    fields = _emitted_fields()
    for keys in lists:
        assert keys and set(keys) <= fields, keys
