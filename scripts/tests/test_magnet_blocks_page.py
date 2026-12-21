"""scripts/magnet_blocks_page.py のテスト (navi-brain#218: マグネットブロック /magnet-blocks/)。

商品名・仕様の文は 2026-12-21 の実データから取った。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import magnet_blocks_page as mb  # noqa: E402
from build_feature_lists import ArticleRecord, _record_to_payload_common  # noqa: E402


def _raw(name, asin="B000000000", other=(), full="", brand=""):
    return {"product": {"asin": asin, "name": name, "name_full": full, "brand": brand},
            "technical_specs": {"other": list(other)}}


def _rec(asin, name, ivs=80, price=5000):
    return ArticleRecord(asin=asin, slug=asin, name=name, image=None, ivs_score=ivs / 20, ivs_100=ivs,
                         best_price=price, best_platform="Amazon",
                         amazon_url=f"https://www.amazon.co.jp/dp/{asin}")


@pytest.mark.parametrize("name,asin,want", [
    ("マグビルド カラーズ 130ピース", "", "panel"),
    ("CONNETIX パステルスターターパック", "", "panel"),
    ("ボーネルンド マグ・フォーマー ベーシックセット", "", "frame"),
    ("ピタゴラス BASIC ボールコースター", "", "pythagoras"),
    ("ゲオマグ マジキューブ 32ピース", "", "cube"),        # ゲオマグでも立方体が先
    ("ゲオマグ クラシック 25ピース", "", "stick"),
    ("スマートマックス スターター", "", "stick"),
    ("Tegu Daredevil", "", "wood"),
    # 同じメーカーでも形が違う (商品画像で確かめた)
    ("Jasonwell 108pcs マグネットブロック", "B089W6WFWZ", "panel"),
    ("Jasonwell マグネットブロック 42pcs", "B07KQ4CLST", "frame"),
    ("Jasonwell マグネットブロック 200pcs", "B0XXXXXXXX", None),  # 形を確かめていない物は載せない
    ("マジックキューブ昆虫", "B07KYZ9KP1", "cube"),
    # 載せない物
    ("マジックキューブ MagicCube", "B0CS9NM5YP", None),          # 六面パズル
    ("ボーネルンド マグ・フォーマー 六角形 12ピース", "", None),
    ("Connetix 交換用ボールパック 12個", "", None),
    ("CONNETIX クリア長方形パック", "", None),
    ("ピタゴラスイッチ ドミノ", "", None),
    ("レゴ クラシック", "", None),
])
def test_kind(name, asin, want):
    k = mb.kind_of(_raw(name, asin or "B000000000"))
    assert (k.key if k else None) == want


@pytest.mark.parametrize("name,full,other,want", [
    ("Jasonwell 108pcs マグネットブロック", "", [], 108),
    ("PicassoTiles 333ピース", "", [], 333),
    ("マグネットブロック 100pcsセット", "", [], 100),
    ("ラウンドハウス", "", ["対象年齢3歳以上", "8種40パーツ入り"], 40),
    ("Vexolite", "", ["マグネット内蔵", "150ピース入り", "光るブロック3個付き"], 150),
    ("Tegu Pip 1~99歳用", "", ["対象年齢:1歳以上"], None),
    ("ゲオマグ Pro", "対象年齢 8歳以上 2026年版", [], None),
])
def test_pieces(name, full, other, want):
    assert mb.pieces_of(_raw(name, full=full, other=other)) == want


def _build(items):
    """items: (asin, 商品名, スコア, 値段, ブランド)"""
    recs = [_rec(a, n, ivs, price) for a, n, ivs, price, _ in items]
    raw = {a: _raw(n, a, brand=b) for a, n, _, _, b in items}
    return mb.build_payload(recs, raw, {a: 36 for a, *_ in items}, generated_at="2026-12-21T00:00:00+00:00",
                            rank_days_threshold=3, serialize=_record_to_payload_common)


def _many():
    return ([(f"P{i:09d}", f"マグビルド セット{i} {60 + i}ピース", 90 - i, 6000, "KitWell") for i in range(7)]
            + [(f"C{i:09d}", f"CONNETIX セット{i} {30 + i}ピース", 70 - i, 9000, "CONNETIX") for i in range(3)]
            + [(f"F{i:09d}", f"マグ・フォーマー {20 + i}ピース", 80 - i, 4000, "ボーネルンド" if i % 2 else "マグフォーマー")
               for i in range(6)])


def test_payload_groups_caps_brand_and_computes_unit_price():
    p = _build(_many())
    kinds = {k["key"]: k["count"] for k in p["magnet_page"]["kinds"]}
    assert list(kinds) == ["panel", "frame"]
    assert kinds["panel"] == 8  # KitWell 3 + CONNETIX 3 で足りない 2 件は、外した KitWell から戻す
    assert kinds["frame"] == 6
    first = p["items"][0]
    assert first["magnet"]["pieces"] == 60 and first["magnet"]["unit_price"] == 100
    assert [e["rank"] for e in p["items"] if e["kind"] == "frame"] == [1, 2, 3, 4, 5, 6]


def test_brand_cap_prefers_other_makers():
    items = _many() + [(f"X{i:09d}", f"magna-tiles セット{i} {40 + i}ピース", 50 - i, 9000, "Magna-Tiles") for i in range(3)]
    items += [("Y000000001", "Magna-Tiles 32ピース", 40, 9000, "B")]
    panel = [e["name"] for e in _build(items)["items"] if e["kind"] == "panel"]
    assert len(panel) == 8 and sum("マグビルド" in n for n in panel) == 3


def test_contained_name_is_a_different_product():
    """「ボールコースター」と「ボールコースターサウンド」は別商品。同じ名前だけを 1 件にする。"""
    items = _many() + [("Q000000001", "ピタゴラス BASIC ボールコースター", 60, 3000, "ピープル"),
                       ("Q000000002", "ピタゴラス BASIC ボールコースターサウンド", 59, 5000, "ピープル"),
                       ("Q000000003", "ピタゴラス BASIC ボールコースター", 58, 3000, "ピープル")]
    assert [e["asin"] for e in _build(items)["items"] if e["kind"] == "pythagoras"] == ["Q000000001", "Q000000002"]


def test_maker_absorbs_spelling():
    """実データの表記ゆれ。まとまらないと 1 社の上限が効かない (12-21 に板の形 8 件中 6 件が 1 社になった)。"""
    kit = {mb._maker(_raw("マグビルド セット", brand=b)) for b in ("KitWell", "KitWell (キットウェル)", "キットウェル")}
    mag = {mb._maker(_raw("マグ・フォーマー", brand=b)) for b in ("ボーネルンド", "ボーネルンド(BorneLund)", "マグフォーマー")}
    pic = {mb._maker(_raw(n, brand="PicassoTiles")) for n in ("PicassoTiles 333ピース", "ピカソタイルズ 60ピース")}
    assert len(kit) == len(mag) == len(pic) == 1
    assert mb._maker(_raw("x", brand="Jasonwell")) == mb._maker(_raw("y", brand="Jasonwell"))
    assert mb._maker(_raw("x", brand="Jasonwell")) != mb._maker(_raw("x", brand="Gemmicc"))
    assert mb._maker(_raw("x", brand="未知のA")) != mb._maker(_raw("x", brand="未知のB"))


def test_too_few_items_builds_nothing():
    p = _build(_many()[:6])
    assert p["items"] == [] and p["skipped"].startswith("too_few")


def test_every_kind_has_connect_text_and_limit():
    for k in mb.KINDS:
        text, sources = mb.CONNECT[k.key]
        assert text and all(u.startswith("https://") for _, u in sources)
        assert mb.MAX_PER_KIND[k.key] >= mb.MIN_PER_KIND
    assert set(mb._BY_ASIN.values()) <= set(mb.KIND_ORDER)
