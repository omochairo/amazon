"""partials/ip_hub.html: 最初の画面に入る先頭の商品画像だけを優先して読む (#14233)。

「観点別のいちばん」の節が無いページでは「どれを選ぶ？」の先頭の画像がスマホの LCP になる。
lazy のままだと読み込みが遅れる。節があるページでは画面の外なので lazy のままにする。
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PARTIALS = ROOT / "hugo/layouts/partials"
HUGO = shutil.which("hugo")


def _item(n: int) -> dict:
    return {"asin": f"B{n}", "name": f"商品{n}", "url_internal": f"/products/b{n}/",
            "image": f"https://example.com/{n}.jpg", "when": "w", "why": "y",
            "amazon_url": f"https://www.amazon.co.jp/dp/B{n}/"}


def _choose_images(tmp_path: Path, axis_count: int) -> list[str]:
    shutil.copytree(PARTIALS, tmp_path / "layouts/partials")
    (tmp_path / "data").mkdir()
    (tmp_path / "hugo.toml").write_text('disableKinds=["taxonomy","term","RSS","sitemap","404"]\n', encoding="utf-8")
    payload = {
        "axis_best": [{"label": f"観点{i}", "value": 5.0, "of": 9, "item": _item(10 + i)} for i in range(axis_count)],
        "narrative": {"choose": [_item(1), _item(2), _item(3)]},
    }
    (tmp_path / "data/hub.json").write_text(json.dumps(payload), encoding="utf-8")
    (tmp_path / "layouts/index.html").write_text(
        '{{ partial "ip_hub.html" (dict "data" site.Data.hub "label" "テスト") }}', encoding="utf-8")
    r = subprocess.run([HUGO, "--source", str(tmp_path)], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stdout + r.stderr
    html = (tmp_path / "public/index.html").read_text(encoding="utf-8")
    assert ("ip-best-list" in html) == (axis_count >= 2)
    imgs = re.findall(r'class="ip-choose-thumb"[^>]*>(<img[^>]*>)', html)
    assert len(imgs) == 3
    return imgs


@pytest.mark.skipif(HUGO is None, reason="hugo が無い")
@pytest.mark.parametrize("axis_count", [0, 1])
def test_first_image_is_prioritized_without_best_section(tmp_path, axis_count):
    first, *rest = _choose_images(tmp_path, axis_count)
    assert 'fetchpriority="high"' in first and "loading=" not in first
    assert all('loading="lazy"' in i and "fetchpriority" not in i for i in rest)


@pytest.mark.skipif(HUGO is None, reason="hugo が無い")
def test_all_images_stay_lazy_with_best_section(tmp_path):
    assert all('loading="lazy"' in i and "fetchpriority" not in i for i in _choose_images(tmp_path, 2))
