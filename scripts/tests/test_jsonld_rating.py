"""navi-brain#292: 検索エンジン向けの評価 (構造化データ) は、ページに出す知育スコアと同じ値にする。

以前は記事 JSON の product.ivs_score (書き手の古い値。無ければ 4.0) を出していて、
8 割の品でページの点と違っていた。
"""
import json
import pathlib

import pytest

import build_post
import no_score_items
import picture_book_trial
from score_calculator import ScoreResult


def _data(asin="B0TESTRATE", brand="コクヨ", **product):
    return {"title": "題", "date": "2026-12-27", "slug": f"2026-12-27-{asin}",
            "editorial_comment": "おもちゃロボの所感。",
            "jsonld": {"product": {"@type": "Product", "name": "名前",
                                   "aggregateRating": {"ratingValue": "4.9"}}},
            "product": {"asin": asin, "name": "名前", "brand": brand, "target_age": "3歳〜", **product}}


def _meta(data, score_result=None):
    build_post._fill_jsonld(data)
    return build_post._frontmatter_meta(data, data["slug"], False, {}, pathlib.Path(__file__),
                                        score_result=score_result)


def _ratings(meta):
    product, review = (json.loads(meta["jsonld"][k]) for k in ("product", "review"))
    return [product["aggregateRating"], review["reviewRating"], review["itemReviewed"]["aggregateRating"]]


@pytest.mark.parametrize("written", [None, 3.4, 4.9])
def test_all_three_ratings_equal_the_page_score(written):
    data = _data() if written is None else _data(ivs_score=written)
    meta = _meta(data)
    for r in _ratings(meta):
        assert float(r["ratingValue"]) * 20 == pytest.approx(meta["ivs_score_100"])
        assert (r["worstRating"], r["bestRating"]) == ("1", "5")


@pytest.mark.parametrize("total,shown", [(92, "4.6"), (61, "3.05"), (59, "2.95"), (100, "5.0")])
def test_rating_is_not_rounded(total, shown):
    base = build_post._page_score(_data())
    sr = ScoreResult(**{**base.__dict__, "total_100": total, "ivs_score": round(total / 20, 2)})
    meta = _meta(_data(), sr)
    assert meta["ivs_score_100"] == total
    assert {r["ratingValue"] for r in _ratings(meta)} == {shown}


@pytest.mark.parametrize("data", [
    _data(brand=""), _data(asin=next(iter(no_score_items._load(str(no_score_items.PATH))))),
    _data(asin=picture_book_trial.asins()[0])])
def test_no_rating_without_a_page_score(data):
    """点が無いのに既定値 (4.0) や記事に書かれた値を出さない。"""
    meta = _meta(data)
    assert "ivs_score_100" not in meta
    assert "Rating" not in json.dumps(meta["jsonld"]) and "review" not in meta["jsonld"]
