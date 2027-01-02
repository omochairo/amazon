"""安全・仕様の主張の根拠に別の商品のページを使わせない (quality_gate・navi-brain#307)。

固定すること:
  - 出典の名前に「競合商品」「類似品」などとある物を、安全・仕様の主張に使うと施行日以降は不合格
  - 既存の記事は減点だけ。比べるための主張と、この商品を見た比較記事は対象にしない
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import quality_gate as qg  # noqa: E402


def _article(name, category="safety", day="2027-02-01"):
    return {
        "slug": f"{day}-B000000000", "date": f"{day}T10:00:00+09:00",
        "sources": [{"id": "s1", "name": "Amazon商品ページ"}, {"id": "s2", "name": name}],
        "claims": [{"claim": "角が丸い", "category": category, "supporting_source_ids": ["s1", "s2"]}],
    }


@pytest.mark.parametrize("name", [
    "Amazon商品ページ (競合商品：MAGBLOCK 30ピース)", "GraviTrax BASE - GO Rotative (競合品)",
    "Amazonレビュー（類似商品） / ぐらぐらタワー", "Amazon 30ピース (参考互換商品) ページ",
    "Logic! CASE Starter Set 6+ (別年齢モデル)", "Amazon商品レビュー / 旧モデル（B07CKSDTL5）",
    "HIKARIRO 類似モデル", "Amazon商品ページ / 競合比較用（オオカミ 14821）",
])
def test_other_product_source_is_rejected(name):
    r = qg.check_claims_not_from_other_product(_article(name))
    assert not r.passed
    old = qg.check_claims_not_from_other_product(_article(name, day="2026-08-01"))
    assert old.passed and old.score < 1.0


@pytest.mark.parametrize("name", [
    "レールキューブの口コミ・レビュー【類似品と比較】", "個人ブログ / 類似品ならこれ一択!マグネットブロック",
    "レゴ特別モデル「45周年記念」", "おもちゃの巣（玩具レビュー）",
])
def test_review_of_this_product_passes(name):
    assert qg.check_claims_not_from_other_product(_article(name)).score == 1.0


def test_comparison_claim_may_cite_competitor():
    assert qg.check_claims_not_from_other_product(
        _article("Amazon商品ページ (競合商品：X)", category="comparative_advantage")).score == 1.0


def test_broken_shapes_do_not_raise():
    for d in ({}, {"claims": ["x"], "sources": ["y"]}, {"claims": None, "sources": None}):
        assert qg.check_claims_not_from_other_product(d).score == 1.0
