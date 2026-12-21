"""scripts/indoor_play_page.py のテスト (navi-brain#218 T1: 体を動かす室内遊具 /indoor-play/)。

商品名・仕様の文は 2026-12-21 の実データから取った。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import indoor_play_page as ip  # noqa: E402
from build_feature_lists import ArticleRecord, _record_to_payload_common  # noqa: E402


def _raw(name, tags=(), other=(), dims=None, full=""):
    return {"product": {"name": name, "name_full": full}, "tags": list(tags),
            "technical_specs": {"other": list(other), "dimensions": dims}}


def _rec(asin, name, ivs=80, price=5000):
    return ArticleRecord(asin=asin, slug=asin, name=name, image=None, ivs_score=ivs / 20, ivs_100=ivs,
                         best_price=price, best_platform="Amazon",
                         amazon_url=f"https://www.amazon.co.jp/dp/{asin}")


@pytest.mark.parametrize("name,tags,want", [
    ("アンパンマン うちの子天才 ジャングルパーク", ["ジャングルジム", "すべり台"], "gym"),
    ("アイリスプラザ すべり台", [], "gym"),
    ("ミッフィー ホームトランポリン", [], "trampoline"),
    ("FUN FUN JUMPER", ["トランポリン"], "trampoline"),
    ("ボーネルンド ファン・ジャンパー", ["トランポリン"], "bounce"),   # タグより名前の種類が先
    ("ロディ ニーノニーノ", ["室内遊具"], "bounce"),
    ("ソフトブロック クッション滑り台", [], "soft"),                   # すべり台より先
    ("ホームテイスト 積み木クッション BLOCCHI", [], "soft"),
    ("アンジュスマイル ボールプール 折りたたみ", [], "ballpool"),
    ("トイローヤル モンポケ ボールハウス", [], "ballpool"),
    ("ボールプール カラーボール100個付", [], "ballpool"),             # 玉が付くだけの本体は落とさない
    ("ソフトブロック アスレチック ボールプール付き", [], "soft"),
    # 遊具でない物
    ("カラーボール ボールプール用 100個", [], None),
    ("LINXAS 子供用プール 折りたたみ ボールプール", [], None),
    ("DIY ダンボールハウス", [], None),
    ("犬用 ボールプール", [], None),
    ("GraviTrax 追加パーツ トランポリン", ["トランポリン"], None),
    ("滑り台付き 3m大型ファミリープール", [], None),
    ("Hugmuu カラーボール", ["ボールプール"], None),
    ("ソフトブロック 50ピース", ["ソフトブロック"], None),
    ("ジービーズ", ["ホッピング"], None),
    ("アンパンマンカー メロディ付き", [], None),
    ("たたいて ベビードラム", ["メロディ"], None),
])
def test_kind(name, tags, want):
    k = ip.kind_of(_raw(name, tags))
    assert (k.key if k else None) == want


@pytest.mark.parametrize("other,features,want", [
    (["耐荷重: 50kg"], [], 50),
    (["制限体重（耐荷重）: 70kg"], [], 70),
    ([], ["【耐荷重】約120kg", "【推奨上限体重】60kg"], 120),
    ([], ["耐荷重:110 キログラム"], 110),
    ([], ["重量制限25kg"], 25),
    (["最大体重250ポンド"], [], 113),                # 端数は切り捨て
    (["重さ: 13kg"], ["梱包重量 14.6kg"], None),      # 本体の重さは耐荷重ではない
    (["耐荷重は説明書を確認。本体 12kg"], [], None),  # 文をまたいで読まない
])
def test_load(other, features, want):
    assert ip.load_of(_raw("x", other=other), {"features": features}) == want


def test_foldable():
    assert ip.foldable(_raw("x", other=["折りたたみ可能"]))
    assert ip.foldable(_raw("x"), {"features": ["折りたたみができるからコンパクト収納。"]})
    assert not ip.foldable(_raw("x"))
    assert not ip.foldable(_raw("x", other=["折りたたみはできません"]))
    assert not ip.foldable(_raw("x", other=["折りたためません"]))


def test_size():
    d = {"width": "463mm", "depth": "1340mm", "height": "766mm"}
    assert ip.size_of(_raw("x", dims=d)) == "幅46.3×奥行134×高さ76.6cm"
    assert ip.size_of(_raw("x", dims={"width": "100cm", "depth": "100cm"})) == "幅100×奥行100cm"
    assert ip.size_of(_raw("x", dims={"height": "720mm"})) is None
    # 記事の寸法が箱の大きさのことがある商品 (B089Y3VR2Q)
    assert ip.size_of(_raw("x", dims=d), {"features": ["【梱包サイズ】 約W52xH50.5xD51.5cm"]}) is None


def _many(n_gym=8, n_tra=5):
    names = [(f"G{i:03d}", f"すべり台 型番{chr(65 + i) * 6}") for i in range(n_gym)]
    names += [(f"T{i:03d}", f"トランポリン 型番{chr(75 + i) * 6}") for i in range(n_tra)]
    recs = [_rec(a, n, ivs=90 - i) for i, (a, n) in enumerate(names)]
    raw = {a: _raw(n, other=[f"耐荷重: {30 + i}kg"]) for i, (a, n) in enumerate(names)}
    return recs, raw


def _build(recs, raw, mm=None, items=None):
    return ip.build_payload(recs, raw, mm if mm is not None else {r.asin: 24 for r in recs},
                            generated_at="2026-12-21T00:00:00+00:00", rank_days_threshold=3,
                            serialize=_record_to_payload_common,
                            amazon_item_of=lambda a: (items or {}).get(a))


def test_payload_groups_by_kind_in_display_order():
    recs, raw = _many()
    p = _build(recs, raw)
    assert p["count"] == 13
    assert [(k["key"], k["count"]) for k in p["indoor_page"]["kinds"]] == [("gym", 8), ("trampoline", 5)]
    assert [e["rank"] for e in p["items"] if e["kind"] == "trampoline"] == [1, 2, 3, 4, 5]
    assert p["indoor_page"]["load_known"] == 13
    faq = {f["q"]: f["a"] for f in p["indoor_page"]["faq"]}
    assert "42kg" in faq["大人が一緒に乗っても大丈夫ですか？"]
    assert "1歳から使える室内遊具は？" not in faq  # 2 歳からの物しか無い


def test_too_few_items_builds_nothing():
    recs, raw = _many(6, 5)
    p = _build(recs, raw)
    assert p["items"] == [] and p["skipped"].startswith("too_few")


def test_single_item_kind_is_dropped():
    recs, raw = _many(12, 1)
    assert [k["key"] for k in _build(recs, raw)["indoor_page"]["kinds"]] == ["gym"]


def test_same_features_is_one_product():
    """名前と ASIN が違っても、Amazon の特徴の文が同じなら 1 件 (B0FWRZQWSD と B0HDCQ1RQ8)。"""
    recs, raw = _many(13, 0)
    long = "登ったり滑ったり積み上げたり。" * 10
    p = _build(recs, raw, items={"G000": {"features": [long]}, "G005": {"features": [long]},
                                 "G001": {"features": ["(C)Mercis bv"]}, "G002": {"features": ["(C)Mercis bv"]}})
    asins = [e["asin"] for e in p["items"]]
    assert "G000" in asins and "G005" not in asins
    assert "G001" in asins and "G002" in asins  # 短い定型文では同じとみなさない


def test_unknown_age_is_kept():
    recs, raw = _many()
    p = _build(recs, raw, mm={})
    assert p["count"] == 13 and p["items"][0]["age_min_months"] is None


def test_one_tatami_when_no_dimensions():
    recs, raw = _many()
    p = _build(recs, raw, items={"G000": {"features": ["一畳以内に置けるコンパクト設計。"]}})
    assert p["items"][0]["indoor"]["size"] == "1畳に収まる"


def test_soft_block_name_with_athletic_first():
    # 「アスレチックソフトブロック」のように語の順が逆の商品名も拾う
    assert ip.kind_of(_raw("ふやせるアスレチックソフトブロック")).key == "soft"
