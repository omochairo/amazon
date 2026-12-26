"""作り手の裏付けの台帳 (navi-brain#293)。"""
from __future__ import annotations

import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import maker_evidence as me  # noqa: E402
from brand_normalizer import NormalizedBrand  # noqa: E402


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
    assert me.award_of("B0X", 3, "", f, root) == "日本おもちゃ大賞"
    assert me.award_of("B0X", 1, "", f, root) == ""      # 売り手の書いた「受賞」だけでは上げない
    assert me.award_of("B0AWARD001", 3, "", [], root) == "グッド・トイ"
    assert me.award_of("B0X", 3, "", ["シリーズ累計で日本おもちゃ大賞を受賞"], root) == ""


def test_refresh_only_adds(root, monkeypatch):
    monkeypatch.setattr(me, "collect_prefixes", lambda r: {"4900000": "新しい会社", "4904810": "別の名前"})
    monkeypatch.setattr(me, "collect_store_listed", lambda r: {"B0STORE002"})
    assert me.refresh(root) == {"jan_prefixes": 1, "store_listed": 1}
    d = json.loads((root / "data" / "maker_evidence.json").read_text(encoding="utf-8"))
    assert d["jan_prefixes"] == {"4904810": "タカラトミー", "4900000": "新しい会社"}
    assert d["store_listed"] == ["B0STORE001", "B0STORE002"] and d["awards"] and d["makers"]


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
