"""紙の絵本に点を付けず 5 項目を出す (navi-brain#291)。"""
import json
import pathlib
import sys

import jinja2
import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import build_brand_hub_stats  # noqa: E402
import build_post  # noqa: E402
import page_scores  # noqa: E402
import picture_book_guide as guide  # noqa: E402
import picture_book_trial  # noqa: E402
import score_claims  # noqa: E402

BOOK, OTHER_BOOK, TOY = "4834008991", "4834008533", "B000000001"


def _article(asin, age="0歳〜4歳"):
    return {"title": "題", "date": "2026-12-26", "slug": f"2026-12-26-{asin}",
            "editorial_comment": "指さしで楽しめる一冊です。",
            "narrative": {"why_this_product": "理由", "daily_use": "使い方", "safety_note": "注意"},
            "product": {"asin": asin, "name": "名前", "brand": "福音館書店", "target_age": age,
                        "ivs_score": 3.1, "ivs_detail": {"total_100": 62},
                        "prices": {"amazon": {"price": 990}}}}


def test_every_guide_entry_is_a_trial_book_with_known_keys():
    data = guide._load(str(guide.PATH))
    keys = {"fun"} | {k for k, _, _ in guide.ROWS}
    assert set(data["books"]) <= set(picture_book_trial.asins())
    for asin, book in data["books"].items():
        assert set(book) <= keys, asin
        assert book.get("play") and 1 <= len(book["fun"]) <= 2, asin
        assert set(book["fun"]) <= set(data["fun_types"]), asin
        # 確かめられない項目は行ごと書かない。おもちゃ用のことばも持ち込まない
        text = "".join(str(v) for v in book.values())
        assert not any(w in text for w in ("不明", "スコア", "認証", "STマーク", "誤飲")), asin


@pytest.mark.parametrize("asin", sorted(guide._load(str(guide.PATH))["books"]))
def test_kumon_claim_matches_the_sales_page_category(asin):
    path = ROOT / "data" / "raw" / "per_asin" / asin / "amazon.json"
    if not path.is_file():
        pytest.skip("amazon.json なし")
    claimed = "くもん" in str(guide._load(str(guide.PATH))["books"][asin].get("loved"))
    listed = "くもんのすいせん図書" in path.read_text(encoding="utf-8")
    if asin == "459106476X":  # 販売ページの分類に無く、記事の出典 (ポプラ社の発表) で確かめた
        return
    assert claimed <= listed


def test_view_is_none_for_toys_and_age_only_for_unwritten_books(monkeypatch):
    assert guide.view(TOY, "3歳〜") is None
    monkeypatch.setattr(guide, "_load", lambda _p: {})
    v = guide.view(BOOK, "0歳〜4歳")
    assert [r["key"] for r in v["rows"]] == ["age"] and v["fun"] == [] and not v["has_make"]


def test_front_matter_and_jsonld_have_no_score_for_books():
    def meta(asin):
        data = _article(asin)
        build_post._fill_jsonld(data)
        return build_post._frontmatter_meta(data, data["slug"], False, {}, pathlib.Path(__file__))

    book, toy = meta(BOOK), meta(TOY)
    for key in ("ivs_score", "ivs_score_100", "score_breakdown", "ivs_axes"):
        assert key not in book and key in toy
    assert book["picture_book"] is True and "さがす" in book["book_fun"]
    assert "picture_book" not in toy and "book_fun" not in toy
    assert "Rating" not in json.dumps(book["jsonld"]) and "howto" not in book["jsonld"]
    assert "aggregateRating" in toy["jsonld"]["product"] and "review" in toy["jsonld"]
    assert page_scores.entry_from_meta(book) is None


def test_other_pages_do_not_recalculate_a_score():
    data = _article(BOOK)
    assert score_claims.compute_view(data) is None
    assert build_brand_hub_stats._calc_total_100(
        data, build_post.normalize_brand("福音館書店"), BOOK) is None


def test_article_index_and_related_books(tmp_path):
    for asin, age in ((BOOK, "0歳〜4歳"), (OTHER_BOOK, "0歳〜4歳"), ("4834000826", "3歳〜"), (TOY, "0歳〜")):
        a = _article(asin, age)
        (tmp_path / f"{a['slug']}.json").write_text(json.dumps(a), encoding="utf-8")
    index = build_post._build_article_index(tmp_path)
    assert index[BOOK]["ivs_score_100"] is None and index[TOY]["ivs_score_100"]
    data = _article(BOOK)
    data["book_guide"] = guide.view(BOOK, "0歳〜4歳")
    data["competitive_analysis"] = [{"asin": "B0GOODS001", "name": "グッズ"}]
    build_post._override_competitive_analysis(data, tmp_path)
    build_post._recommend_related_books(data, index, "", "tag-22")
    cards = data["competitive_analysis"]
    assert [c["asin"] for c in cards] == [OTHER_BOOK]  # おもちゃ・グッズ・年齢の離れた絵本は出ない
    assert "internal_ivs_score_100" not in cards[0]
    assert "同じ" in cards[0]["related_label"]
