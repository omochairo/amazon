"""focus_products.py（注力先のページに並ぶ商品・navi-brain#185 U6）のテスト。"""
from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import focus_products as fp  # noqa: E402


def _w(d: Path, name: str, obj) -> None:
    (d / f"{name}.json").write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")


def _item(asin: str, rank: int, name: str = "") -> dict:
    return {"rank": rank, "asin": asin, "name": name or asin}


def _features(d: Path) -> Path:
    _w(d, "xmas_index", [{"key": "xmas-age-3", "label": "3歳", "url": "/xmas-age-3/"}])
    _w(d, "xmas-age-3", {"items": [_item("B0XMAS0001", 1), _item("B0SHARED01", 2)]})
    _w(d, "hub_index", [{"key": "ip-anpanman", "label": "アンパンマン", "url": "/anpanman-toys/"},
                        {"key": "age-3", "label": "3歳", "url": "/age-3/"}])
    _w(d, "ip-anpanman", {"label": "アンパンマン", "items": [_item("B0SHARED01", 1), _item("B0CHAR0002", 2)],
                          "lineup": [_item("B0LINEUP01", 1)]})
    _w(d, "cmp-kotobazukan", {"label": "ことばずかん", "compare_page": {"url": "/kotobazukan-hikaku/"},
                              "items": [_item("B0CMP00001", 1)]})
    _w(d, "new_arrivals", {"top": [_item("B0NEW00001", 1)], "age": {"age-3": [_item("B0NEW00002", 1)]}})
    _w(d, "birthday_index", [{"key": "birthday-age-2", "label": "2歳", "url": "/birthday-age-2/"}])
    _w(d, "birthday-age-2", {"items": [_item("B0GIFT0001", 1), _item("bad", 2)]})
    _w(d, "family-games", {"label": "家族で遊べるゲーム", "items": [_item("B0GAME0001", 1)]})
    return d


def test_order_and_merge(tmp_path):
    rows = fp.collect(_features(tmp_path), dt.date(2026, 12, 10))
    asins = [r["asin"] for r in rows]
    # クリスマス（期限あり）→ キャラクター → 新着 → 誕生日・ゲーム。同じ種類の中は順位の順
    assert asins == ["B0XMAS0001", "B0SHARED01", "B0CMP00001", "B0CHAR0002", "B0NEW00001", "B0NEW00002",
                     "B0GAME0001", "B0GIFT0001"]
    shared = rows[1]
    # 2 つのページに並ぶ商品は 1 件にまとめ、ページを両方持つ。最も強いページで種類と順位を決める
    assert [p["key"] for p in shared["pages"]] == ["xmas-age-3", "ip-anpanman"]
    assert shared["kind"] == "xmas" and shared["due"] == "2026-12-24" and shared["best_rank"] == 2
    # ハブの一覧（lineup）は入れない。ASIN でないものは捨てる
    assert "B0LINEUP01" not in asins and "BAD" not in asins
    by = {r["asin"]: r for r in rows}
    assert by["B0CHAR0002"]["pages"][0]["url"] == "/anpanman-toys/"
    assert by["B0CMP00001"]["pages"][0]["url"] == "/kotobazukan-hikaku/"
    assert by["B0NEW00002"]["pages"][0]["label"] == "3歳の新着"


def test_xmas_closes_after_last_day(tmp_path):
    rows = fp.collect(_features(tmp_path), dt.date(2026, 12, 21))
    asins = {r["asin"] for r in rows}
    assert "B0XMAS0001" not in asins
    # キャラクターのページにも並ぶ商品は残り、期限は無くなる
    shared = next(r for r in rows if r["asin"] == "B0SHARED01")
    assert shared["kind"] == "character" and shared["due"] == ""
    # 11 月はクリスマスのページを出し、10 月は出さない
    assert any(r["kind"] == "xmas" for r in fp.collect(tmp_path, dt.date(2026, 11, 30)))
    assert not any(r["kind"] == "xmas" for r in fp.collect(tmp_path, dt.date(2026, 10, 31)))


def test_main_reads_features_dir(tmp_path):
    out = tmp_path / "focus.json"
    assert fp.main(["--features-dir", str(_features(tmp_path)), "--out", str(out), "--today", "2026-12-10"]) == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["today"] == "2026-12-10" and len(payload["products"]) == 8
    assert set(payload["kinds"]) == set(fp.KIND_ORDER)
