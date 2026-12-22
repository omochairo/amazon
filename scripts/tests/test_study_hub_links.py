"""学び系のタグのページ → 特集への案内 (partials/study_hub_links.html・navi-brain#280)。"""
import json
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[2]
PARTIAL = (ROOT / "hugo/layouts/partials/study_hub_links.html").read_text(encoding="utf-8")
TERM = (ROOT / "hugo/layouts/_default/term.html").read_text(encoding="utf-8")
ENTRIES = re.findall(r'\(dict "key" "([a-z]+)" "url" "([a-z-]+)/"', PARTIAL)


def test_links_point_to_existing_hubs():
    assert [k for k, _ in ENTRIES] == ["math", "shape", "kotoba", "hiragana"]
    for key, url in ENTRIES:
        page = (ROOT / f"hugo/content/{url}.md").read_text(encoding="utf-8")
        assert f"feature_type: {key}" in page
        data = json.loads((ROOT / f"hugo/data/features/{key}.json").read_text(encoding="utf-8"))
        assert data["items"]


def test_only_tag_pages_call_it():
    assert re.search(r'eq \$kind "tags" \}\}\s*\{\{- partial "study_hub_links\.html"', TERM)
