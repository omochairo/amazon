"""安全性を言葉で出す (navi-brain#291) と、点を付けない品の一覧のテスト。"""
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

import no_score_items  # noqa: E402
import picture_book_trial  # noqa: E402
import safety_words  # noqa: E402
import score_calculator as calc  # noqa: E402
from brand_normalizer import normalize  # noqa: E402


def _art(certs, claim="", urls=("https://www.amazon.co.jp/dp/B0X", "https://www.maker.example/p")):
    ids = [f"s{i}" for i in range(len(urls))]
    return {"product": {"asin": "B0TESTSAFE", "certifications": certs},
            "sources": [{"id": i, "url": u} for i, u in zip(ids, urls)],
            "claims": [{"claim": claim, "supporting_source_ids": ids}]}


def test_mark_with_evidence_prefers_non_shop_source():
    v = safety_words.view(_art(["ST"], "STマークを取得している"))
    assert v["marks"] == [{"label": "STマーク", "url": "https://www.maker.example/p", "host": "maker.example"}]
    assert v["none_text"] is None


@pytest.mark.parametrize("certs, claim", [
    ([], "STマークを取得している"),           # 記録が無い
    (["ST"], "STEM教育に向く"),               # STEM は ST ではない
    (["ST"], "STマーク基準相当の安全性"),      # 相当は取得ではない
    (["ST"], "STマークの表示は確認できない"),
    (["ST"], "STマークの記載はない"),
    (["FSC"], "FSC認証の木材を使用"),          # 木材の産地の認証
    (["CE"], "ST マーク取得"),                 # 別の認証の記述
])
def test_no_mark_without_matching_evidence(certs, claim):
    v = safety_words.view(_art(certs, claim))
    assert v["marks"] == [] and v["none_text"] == safety_words.NONE_TEXT


def test_missing_source_is_not_evidence():
    assert safety_words.view(_art(["ST"], "STマーク取得", urls=()))["marks"] == []


def test_food_law_is_not_a_toy_mark():
    v = safety_words.view(_art(["食品衛生法"], "食品衛生法に適合した塗料"))
    assert v["marks"] == [] and v["food"]["host"] == "maker.example" and v["none_text"]


def test_broken_fields_do_not_raise():
    for a in ({}, {"product": None}, {"product": {"certifications": None}, "claims": None, "sources": None},
              {"product": {"certifications": ["ST"]}, "claims": ["STマーク"], "sources": ["x"]}):
        assert safety_words.view(a)["marks"] == []


def test_reason_text_does_not_depend_on_maker():
    reasons = {calc._safety_score(normalize(b), {"certifications": c})[1]
               for b in ("レゴ", "くもん出版", "無名ブランドXYZ") for c in ([], ["ST"])}
    assert len(reasons) == 1


def test_no_score_list():
    items = no_score_items._load(str(no_score_items.PATH))
    assert len(items) >= 100
    assert not set(items) & set(picture_book_trial.asins())
    a = next(iter(items))
    assert no_score_items.is_non_toy(a) and no_score_items.is_no_score(a)
    book = picture_book_trial.asins()[0]
    assert not no_score_items.is_non_toy(book) and no_score_items.is_no_score(book)
    assert not no_score_items.is_no_score("B0TESTSAFE") and not no_score_items.is_no_score(None)


def test_unreadable_list_is_empty(tmp_path):
    assert no_score_items._load(str(tmp_path / "none.yaml")) == {}


def test_front_matter_has_no_score_for_listed_items():
    import build_post
    import score_claims
    item = next(iter(no_score_items._load(str(no_score_items.PATH))))

    def meta(asin):
        data = {"title": "題", "date": "2026-12-26", "slug": f"2026-12-26-{asin}",
                "narrative": {"why_this_product": "理由", "daily_use": "使い方", "safety_note": "注意"},
                **_art(["ST"], "STマーク取得")}
        data["product"].update(asin=asin, name="名前", brand="コクヨ", ivs_score=3.1, target_age="3歳〜")
        build_post._fill_jsonld(data)
        return data, build_post._frontmatter_meta(data, data["slug"], False, {}, pathlib.Path(__file__))

    data, m = meta(item)
    assert m["no_score"] is True and "picture_book" not in m and "safety_marks" not in m
    for key in ("ivs_score", "ivs_score_100", "score_breakdown", "ivs_axes"):
        assert key not in m
    assert "aggregateRating" not in str(m["jsonld"]) and "review" not in m["jsonld"]
    assert score_claims.compute_view(data) is None
    _, toy = meta("B0TESTSAFE")
    assert toy["ivs_score_100"] and "safety" not in toy["ivs_axes"] and toy["safety_marks"] == ["STマーク"]


def test_search_index_has_keys_the_diagnosis_reads():
    # 診断・検索は /search.json、比較・お気に入りは /index.json を読む
    root = pathlib.Path(__file__).resolve().parents[2] / "hugo" / "layouts" / "_default"
    for name in ("index.json", "index.searchindex.json"):
        text = (root / name).read_text(encoding="utf-8")
        assert '"no_score"' in text and '"safety_marks"' in text and '"book_fun"' in text, name
