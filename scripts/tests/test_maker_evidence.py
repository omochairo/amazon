"""作り手の裏付けの台帳 (navi-brain#293)。"""
from __future__ import annotations

import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import maker_evidence as me  # noqa: E402
from brand_normalizer import NormalizedBrand, normalize  # noqa: E402


@pytest.fixture()
def root(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "maker_evidence.json").write_text(json.dumps({
        "jan_prefixes": {"4904810": "タカラトミー"}, "store_listed": ["B0STORE001"],
        "makers": {"SHIMATARO": {"level": 2}, "よい会社": {"level": 3}}, "awards": {"B0AWARD001": "グッド・トイ"},
    }, ensure_ascii=False), encoding="utf-8")
    return tmp_path


def brand(tier="D", name="x"):
    return NormalizedBrand(canonical=name, tier=tier, region="JP")


def test_jan_prefix():
    assert me.jan_prefix("4904810123456") == "4904810" and me.jan_prefix("4589876543210") == "458987654"
    assert me.jan_prefix("123") is None and me.jan_prefix(None) is None


@pytest.mark.parametrize("asin,tier,raw,jan,want", [
    ("B0X", "A", "", None, 3), ("B0X", "D", "無名", "4904810000001", 3), ("B0STORE001", "D", "無名", None, 3),
    ("B0AWARD001", "D", "無名", None, 3), ("B0X", "D", "SHOP SHIMATARO", None, 2),
    ("B0X", "D", "よい会社", None, 3), ("B0X", "D", "無名", "6900000000000", 1),
])
def test_level_of(root, asin, tier, raw, jan, want):
    assert me.level_of(asin, brand(tier, raw or "x"), raw, jan, root) == want


def test_award_text_counts_only_for_verified_makers(root):
    f = ["日本おもちゃ大賞 2024 優秀賞を受賞した積み木"]
    assert me.awards_of("B0X", 3, "", f, root) == ["日本おもちゃ大賞"]
    assert me.awards_of("B0X", 1, "", f, root) == []      # 売り手の書いた「受賞」だけでは印を付けない
    assert me.awards_of("B0AWARD001", 3, "", [], root) == ["グッド・トイ"]
    assert me.awards_of("B0X", 3, "", ["シリーズ累計で日本おもちゃ大賞を受賞"], root) == []
    assert me.awards_of("B0X", 3, "", ["ドイツ年間ゲーム大賞2023推薦リスト入り＆フランスゲーム大賞にも"], root) == []
    assert me.awards_of("B0X", 3, "日本おもちゃ大賞2024 ノミネート、優秀賞を争う", [], root) == []


def test_official_year_replaces_the_plain_name(root):
    p = root / "data" / "maker_evidence.json"
    d = json.loads(p.read_text(encoding="utf-8"))
    p.write_text(json.dumps({**d, "goodtoy": {"B0AWARD001": 2021, "B0BOTH0001": 2024}}, ensure_ascii=False), encoding="utf-8")
    me._load.cache_clear()
    assert me.awards_of("B0AWARD001", 3, "グッドトイ受賞 積み木", [], root) == ["グッド・トイ2021"]
    assert me.awards_of("B0BOTH0001", 3, "", ["グッドデザイン賞を受賞"], root) == ["グッド・トイ2024", "グッドデザイン賞"]


# ---------------------------------------------------------------- 実績の厚い会社

def item(asin, name, raw, jan=None, title=""):
    return {"asin": asin, "name": name, "raw": raw, "brand": normalize(raw), "title": title, "jan": jan}


def test_company_key():
    assert me.company_key("レゴジャパン(株)") == "レゴ" == me.company_key("LEGO")
    assert me.company_key("（株）ふしぎ商会") == me.company_key("株式会社ふしぎ商会") == "ふしぎ商会"


ROWS = [[2018, "スタッキングビーカー", "ダントーイ社（デンマーク）／株式会社ボーネルンド（東京都）"],
        [2020, "ロジカルルートパズル", "株式会社 くもん出版（東京都）"], [2021, "ジスター", "株式会社GNO（長崎県）"],
        [2023, "マグビルドシリーズ", "株式会社キットウェル（大阪府）"]]


@pytest.mark.parametrize("x,read,want", [
    (item("A", "ボーネルンド スタッキングビーカー", "ボーネルンド(BorneLund)"), {}, 2018),
    (item("A", "くもん出版 ロジカルルートパズル", "くもん出版"), {}, 2020),
    (item("A", "3Dロジカルルートパズル", "くもん出版"), {}, None),                  # 別の品
    (item("A", "スタッキングビーカー", "無名の会社"), {}, None),                     # 会社が違う
    (item("A", "ジスター 天才のはじまり", "ジスター (GESTAR)"), {}, None),
    (item("A", "ジスター 天才のはじまり", "ジスター (GESTAR)"), {"A": "グッド・トイ"}, 2021),   # 読んで確かめた品
    (item("A", "マグビルド スロープセット", "KitWell"), {"A": "グッド・トイ"}, 2023),
    (item("A", "マグビルド スロープセット", "KitWell"), {"A": "日本おもちゃ大賞"}, None),
    (item("A", "ミニジスターの箱", "無名の会社"), {"A": "グッド・トイ"}, None),      # 会社が違えば、名前の一部だけでは付けない
])
def test_match_goodtoy_needs_the_same_product_and_company(x, read, want):
    assert me.match_goodtoy(ROWS, [x], read).get("A") == want


def test_records_and_proven(root):
    items = [item("B0LEGO0001", "レゴ クラシック", "レゴ(LEGO)"), item("B0STORE001", "積み木", "アーテック"),
             item("B0SMALL001", "こま", "ふしぎ商会")]
    p = root / "data" / "maker_evidence.json"
    d = {**json.loads(p.read_text(encoding="utf-8")), "makers": {"ふしぎ商会": {"company": "株式会社ふしぎ商会", "level": 3}}}
    lists = {"members": ["(株)アーテック", "レゴジャパン(株)", "(株)ふしぎ商会", "(株)うちに記事の無い会社"],
             "goodtoy": [[y, "こま", "株式会社すごろくや（東京都）"] for y in (2019, 2020, 2021)]}
    p.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    me._load.cache_clear()
    d["records"] = me.collect_records(lists, items, me.load(root))
    assert d["records"] == {"アーテック": ["member", "store"], "ふしぎ商会": ["member"], "レゴ": ["member"]}
    p.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    me._load.cache_clear()

    def proven(raw, level=3):
        return me.is_proven(level, normalize(raw), raw, None, root)
    assert proven("レゴ") and proven("ボーネルンド")      # 表の大手は、記録が無くても
    assert proven("アーテック")                            # 表では B でも、外の記録が 2 種類
    assert not proven("ふしぎ商会") and not proven("LOTUS LIFE") and not proven("知らない会社")
    assert not proven("レゴ", level=2)


def test_one_company_under_two_names_shares_its_records(root):
    """会員は「ローヤル(株)」、商品のブランドは「トイローヤル」。同じ事業者番号でつなぐ。"""
    p = root / "data" / "maker_evidence.json"
    d = {**json.loads(p.read_text(encoding="utf-8")), "jan_prefixes": {"4903447": "トイローヤル"}}
    p.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    me._load.cache_clear()
    items = [item("B0STORE001", "ラトル", "トイローヤル", "4903447000001"), item("B0R", "歯がため", "ローヤル", "4903447000002")]
    got = me.collect_records({"members": ["ローヤル(株)"], "goodtoy": []}, items, me.load(root))
    assert got["トイローヤル"] == got["ローヤル"] == ["member", "store"]


def test_one_stray_barcode_does_not_join_two_companies(root):
    """販売元の番号が 1 品だけに付いていても、名前の違う会社に実績を分けない。2 品なら分ける。"""
    p = root / "data" / "maker_evidence.json"
    d = {**json.loads(p.read_text(encoding="utf-8")), "jan_prefixes": {"4904810": "タカラトミー"}}
    p.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    me._load.cache_clear()
    items = [item("B0STORE001", "トミカ", "タカラトミー", "4904810000001"), item("B0E1", "箱", "embot", "4904810000002")]
    lists = {"members": ["(株)タカラトミー"], "goodtoy": []}
    assert me.collect_records(lists, items, me.load(root)) == {"タカラトミー": ["member", "store"]}
    more = [*items, item("B0E2", "箱 2", "embot", "4904810000003")]
    assert me.collect_records(lists, more, me.load(root))["embot"] == ["member", "store"]


def test_refresh_keeps_the_old_part_when_it_suddenly_shrinks(root, monkeypatch, capsys):
    p = root / "data" / "maker_evidence.json"
    old = {"goodtoy": {f"B0{i:08d}": 2020 for i in range(10)}, "records": {f"会社{i}": ["member"] for i in range(10)}}
    p.write_text(json.dumps({**json.loads(p.read_text(encoding="utf-8")), **old}, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(me.official_lists, "load", lambda r: {"members": ["(株)あ"], "goodtoy": [[2020, "こま", "あ"]]})
    me._load.cache_clear()
    me.refresh(root)      # 記事が 1 本も読めない日
    d = json.loads(p.read_text(encoding="utf-8"))
    assert d["goodtoy"] == old["goodtoy"] and d["records"] == old["records"]
    assert "前のまま残す" in capsys.readouterr().err


def test_big_names_and_the_small_one_in_the_real_ledger():
    """K の指摘 (2026-12-28): レゴ・ボーネルンドが 4、受賞した 1 品だけのジスターが 5 だった。"""
    me._load.cache_clear()
    for raw in ("レゴ(LEGO)", "ボーネルンド(BorneLund)", "タカラトミー", "学研", "トイローヤル", "ヨシリツ"):
        assert me.is_proven(3, normalize(raw), raw, None), raw
    for raw in ("ジスター (GESTAR)", "LOTUS LIFE", "KitWell", "ManiMani", "PicassoTiles"):
        assert not me.is_proven(3, normalize(raw), raw, None), raw


def test_refresh_only_adds(root, monkeypatch):
    monkeypatch.setattr(me, "collect_prefixes", lambda items: {"4900000": "新しい会社", "4904810": "別の名前"})
    monkeypatch.setattr(me, "collect_store_listed", lambda r: {"B0STORE002"})
    p = root / "data" / "maker_evidence.json"
    p.write_text(json.dumps({**json.loads(p.read_text(encoding="utf-8")), "records": {"レゴ": ["member"]}},
                            ensure_ascii=False), encoding="utf-8")
    me._load.cache_clear()
    assert me.refresh(root) == {"jan_prefixes": 1, "store_listed": 1, "goodtoy": 0, "records": 0}
    d = json.loads((root / "data" / "maker_evidence.json").read_text(encoding="utf-8"))
    assert d["jan_prefixes"] == {"4904810": "タカラトミー", "4900000": "新しい会社"}
    assert d["store_listed"] == ["B0STORE001", "B0STORE002"] and d["awards"] and d["makers"]
    assert d["records"] == {"レゴ": ["member"]}      # 公式の写しが無いときは、会社の実績を消さない


def test_refresh_refuses_a_broken_file(root):
    (root / "data" / "maker_evidence.json").write_text("{", encoding="utf-8")
    with pytest.raises(RuntimeError):
        me.refresh(root)


@pytest.mark.parametrize("broken", ["{", "[]", '{"awards": ["x"]}', '{"makers": {"会社": {}}}',
                                    '{"makers": {"会社": {"level": 4}}}', '{"store_listed": {"x": 1}}'])
def test_a_broken_ledger_stops_instead_of_lowering_every_score(root, broken):
    (root / "data" / "maker_evidence.json").write_text(broken, encoding="utf-8")
    me._load.cache_clear()
    with pytest.raises(RuntimeError):
        me.load(root)


def test_the_real_ledger_is_well_formed():
    me._load.cache_clear()
    assert len(me.load()["makers"]) > 0
