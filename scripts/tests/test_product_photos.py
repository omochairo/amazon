"""商品写真を書き手に直接見せる (navi-brain#287)。ネットワークには出ない。"""
from __future__ import annotations

import io
import json
import sys
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import build_jules_prompt as bjp  # noqa: E402
import product_photos as pp  # noqa: E402

BASE = "https://m.media-amazon.com/images/I/"


def png(size=(1600, 800)):
    b = io.BytesIO()
    Image.new("RGBA", size, "red").save(b, "PNG")
    return b.getvalue()


def item(n=7):
    return {"image": BASE + "a0._SL500_.jpg", "images": [f"{BASE}a{i}._SL500_.jpg" for i in range(n)]}


def test_photo_urls_limit_host_and_dedupe():
    it = item()
    it["images"][1] = it["images"][0]
    it["images"][2] = "https://evil.example/x.jpg"
    it["images"][3] = "http://m.media-amazon.com/images/I/plain.jpg"
    assert pp.photo_urls(it, 5) == [f"{BASE}a{i}._SL500_.jpg" for i in (0, 4, 5, 6)]
    dup = {"images": ["https://[bad/x.jpg", BASE + "b._SL500_.jpg", BASE + "b._SL1000_.jpg", 3]}
    assert pp.photo_urls(dup) == [BASE + "b._SL500_.jpg"]
    assert pp.photo_urls({"image": BASE + "x.jpg"}) == [BASE + "x.jpg"]
    assert pp.photo_urls({}) == [] and pp.photo_urls(None) == [] and pp.photo_urls(item(), 0) == []


def test_fetch_resizes_and_clears_previous_product(tmp_path):
    (tmp_path / "photo5.jpg").write_bytes(b"old product")
    seen = []

    def get(url):
        seen.append(url)
        return png()

    paths = pp.fetch(item(3), tmp_path, get=get)
    assert [p.name for p in paths] == ["photo1.jpg", "photo2.jpg", "photo3.jpg"]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["photo1.jpg", "photo2.jpg", "photo3.jpg"]
    assert all("._SL1000_." in u for u in seen)
    with Image.open(paths[0]) as im:
        assert im.size == (1000, 500) and im.format == "JPEG"


def test_fetch_skips_broken_and_falls_back(tmp_path):
    def get(url):
        if "a0" in url:
            raise OSError("down")
        if "a1" in url:
            return b"not an image"
        return b"" if "_SL1000_" in url else png((300, 300))

    paths = pp.fetch(item(3), tmp_path, get=get)
    assert [p.name for p in paths] == ["photo1.jpg"]
    assert pp.fetch(item(3), tmp_path, get=lambda u: b"") == []
    assert list(tmp_path.iterdir()) == []


def test_fetch_stops_at_total_time(tmp_path):
    now = iter([0, 1, pp.TOTAL_S + 1])
    assert len(pp.fetch(item(5), tmp_path, get=lambda u: png((10, 10)), clock=lambda: next(now))) == 1
    calls = []
    now = iter([0, 1, pp.TOTAL_S + 1, pp.TOTAL_S + 1])  # 大きい版の失敗で時間切れなら、元の版も取りに行かない
    assert pp.fetch(item(5), tmp_path, get=lambda u: calls.append(u) or b"", clock=lambda: next(now)) == []
    assert len(calls) == 1


class _Resp:
    def __init__(self, status=200, chunks=(b"ab", b"cd")):
        self.status_code, self._chunks = status, chunks

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def iter_content(self, n):
        return iter(self._chunks)


def test_get_joins_chunks_and_rejects_error_and_oversize(monkeypatch):
    import requests
    monkeypatch.setattr(pp, "MAX_BYTES", 5)
    for resp, want in ((_Resp(), b"abcd"), (_Resp(404), b""), (_Resp(chunks=(b"abc", b"def")), b"")):
        monkeypatch.setattr(requests, "get", lambda url, **kw: resp)
        assert pp._get(BASE + "x.jpg") == want


AGENTS = "# 規定\n\n## 0. 文体\n落ち着いた文体\n### 細目\n細目の文\n\n## 1. 保護\nPR を作る\n\n## 3. 点数\n点の目安\n\n## 5. 提出\ncommit"


def _repo(tmp_path, monkeypatch, score="点数の注記"):
    d = tmp_path / "data/raw/per_asin/B0TEST0001"
    d.mkdir(parents=True)
    amazon = {"asin": "B0TEST0001", "title": "ブリオ 33506"}
    (d / "amazon.json").write_text(json.dumps({"item": amazon}), encoding="utf-8")
    (tmp_path / "jules").mkdir()
    (tmp_path / "jules/PROMPT_TEMPLATE.md").write_text("TEMPLATE", encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text(AGENTS, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(bjp, "_amazon_item", lambda asin: amazon)
    for name in ("_info_note", "_gsc_note", "_audit_note", "_experience_note"):
        monkeypatch.setattr(bjp, name, lambda asin: "")
    monkeypatch.setattr(bjp, "_score_note", lambda asin: score)


def test_no_web_prompt_drops_repo_rules_and_duplicate_data(tmp_path, monkeypatch):
    _repo(tmp_path, monkeypatch)
    p = bjp.build_prompt("B0TEST0001", today="2026-12-27", no_web=True, excerpts={})
    assert "細目の文" in p and "PR を作る" not in p and "点の目安" not in p
    assert "--- per_asin/amazon.json ---" not in p and p.count("ブリオ 33506") >= 1
    assert bjp.PHOTOS_MARK not in p
    legacy = bjp.build_prompt("B0TEST0001", today="2026-12-27")
    assert "PR を作る" in legacy and "--- per_asin/amazon.json ---" in legacy
    assert "data/articles/2026-12-27-B0TEST0001.json の 1 ファイルのみ" in legacy


def test_no_web_prompt_keeps_score_guide_without_score_note(tmp_path, monkeypatch):
    _repo(tmp_path, monkeypatch, score="")
    p = bjp.build_prompt("B0TEST0001", today="2026-12-27", no_web=True, excerpts={})
    assert "点の目安" in p and "PR を作る" not in p


def test_photos_note_only_when_photos_are_given(tmp_path, monkeypatch):
    _repo(tmp_path, monkeypatch)
    p = bjp.build_prompt("B0TEST0001", today="2026-12-27", no_web=True, excerpts={}, photos=4)
    assert p.count(bjp.PHOTOS_MARK) == 1 and "写真 4 枚" in p
    assert p.index(bjp.PHOTOS_MARK) < p.index("【本日の日付")


def test_agents_sections_real_file_and_fallback():
    text = (Path(__file__).resolve().parents[2] / "AGENTS.md").read_text(encoding="utf-8")
    got = bjp._agents_sections(text, ["0", "3"])
    assert got.startswith("## 0.") and "## 3. 知育スコア" in got
    assert "## 1." not in got and "## 3.5" not in got and "## 5." not in got
    assert bjp._agents_sections("AGENTS", ["0"]) == "AGENTS"
