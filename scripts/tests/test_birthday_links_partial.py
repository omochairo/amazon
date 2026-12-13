"""partials/birthday_links.html: クリスマスのページから同じ年齢の誕生日ページへの案内 (amazon-navi-brain#217)。"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
HUGO = shutil.which("hugo")

XMAS = [
    {"key": "xmas-age-0", "label": "0歳", "hub": "age-0", "kind": "age", "age": "0"},
    {"key": "xmas-age-4", "label": "4歳", "hub": "age-4", "kind": "age", "age": "4"},
    {"key": "xmas-age-5-girl", "label": "5歳の女の子", "hub": "age-4", "kind": "gender", "age": "5", "gender": "girl"},
    {"key": "xmas-grade-low", "label": "小学校低学年", "hub": "age-6", "kind": "grade", "age": "low"},
    {"key": "xmas-age-6", "label": "小学生", "hub": "age-6", "kind": "school", "age": "school"},
]
BDAY = [
    {"key": "birthday-age-4", "label": "4歳", "hub": "age-4", "url": "/birthday-age-4/", "age": "4"},
    {"key": "birthday-age-5", "label": "5歳", "hub": "age-4", "url": "/birthday-age-5/", "age": "5"},
    {"key": "birthday-age-6", "label": "小学生", "hub": "age-6", "url": "/birthday-age-6/", "age": "school"},
]


def _render(tmp_path: Path, cases: list[tuple[str, str]], *, bday=BDAY, xmas=XMAS) -> dict[str, str]:
    (tmp_path / "layouts/partials").mkdir(parents=True)
    (tmp_path / "data/features").mkdir(parents=True)
    (tmp_path / "hugo.toml").write_text('disableKinds=["taxonomy","term","RSS","sitemap","404"]\n', encoding="utf-8")
    shutil.copy(ROOT / "hugo/layouts/partials/birthday_links.html", tmp_path / "layouts/partials")
    for name, rows in (("birthday_index", bday), ("xmas_index", xmas)):
        if rows is not None:
            (tmp_path / f"data/features/{name}.json").write_text(json.dumps(rows), encoding="utf-8")
    body = "".join(f'<section id="{m}:{t}">{{{{ partial "birthday_links.html" (dict "type" "{t}" "mode" "{m}") }}}}</section>'
                   for t, m in cases)
    (tmp_path / "layouts/index.html").write_text(body, encoding="utf-8")
    subprocess.run([HUGO, "--source", str(tmp_path)], check=True, capture_output=True)
    html = (tmp_path / "public/index.html").read_text(encoding="utf-8")
    return dict(re.findall(r'<section id="([^"]+)">(.*?)</section>', html, re.S))


@pytest.mark.skipif(HUGO is None, reason="hugo が無い")
def test_xmas_page_links_to_same_age_birthday_page(tmp_path):
    out = _render(tmp_path, [(x["key"], "xmas") for x in XMAS] + [("age-4", "hub")])
    hrefs = {k: re.findall(r'href="([^"]+)"', v) for k, v in out.items()}
    assert hrefs["xmas:xmas-age-4"] == ["/birthday-age-4/"]
    assert hrefs["xmas:xmas-age-5-girl"] == ["/birthday-age-5/"]  # hub (age-4) でなく年齢で合わせる
    assert hrefs["xmas:xmas-grade-low"] == ["/birthday-age-6/"]
    assert hrefs["xmas:xmas-age-6"] == ["/birthday-age-6/"]
    assert out["xmas:xmas-age-0"].strip() == ""  # 0 歳の誕生日ページは無い
    assert 'data-nav-slot="birthday-xmas-callout"' in out["xmas:xmas-age-4"]
    # 年齢 hub からの案内は今までどおり
    assert hrefs["hub:age-4"] == ["/birthday-age-4/", "/birthday-age-5/"]
    assert 'data-nav-slot="birthday-hub-callout"' in out["hub:age-4"]


@pytest.mark.skipif(HUGO is None, reason="hugo が無い")
@pytest.mark.parametrize("missing", [{"xmas": None}, {"bday": None}, {"xmas": XMAS[:1]}])
def test_xmas_mode_is_silent_without_index(tmp_path, missing):
    out = _render(tmp_path, [("xmas-age-4", "xmas")], **missing)
    assert out["xmas:xmas-age-4"].strip() == ""


def test_feature_page_calls_xmas_mode():
    src = (ROOT / "hugo/layouts/_default/feature.html").read_text(encoding="utf-8")
    assert 'partial "birthday_links.html" (dict "type" $type "mode" "xmas")' in src
