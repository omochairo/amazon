"""安全性を言葉で出す (navi-brain#291) と、点を付けない品の一覧のテスト。"""
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

import no_score_items  # noqa: E402
import picture_book_trial  # noqa: E402
import safety_words  # noqa: E402


def _art(certs, claim="", urls=("https://www.amazon.co.jp/dp/B0X", "https://www.maker.example/p")):
    ids = [f"s{i}" for i in range(len(urls))]
    return {"product": {"asin": "B0TESTSAFE", "certifications": certs},
            "sources": [{"id": i, "url": u} for i, u in zip(ids, urls)],
            "claims": [{"claim": claim, "supporting_source_ids": ids}]}


def test_mark_with_evidence_prefers_non_shop_source():
    v = safety_words.view(_art(["ST"], "STマークを取得している"))
    assert v["marks"] == [{"label": "STマーク", "url": "https://www.maker.example/p", "host": "maker.example"}]
    assert v["said"] is None


@pytest.mark.parametrize("certs, claim", [
    (["ST"], "STEM教育に向く"),               # STEM は ST ではない
    (["ST"], "STマーク基準相当の安全性"),      # 相当は取得ではない
    (["ST"], "STマークの表示は確認できない"),
    (["ST"], "STマークの記載はない"),
    (["FSC"], "FSC認証の木材を使用"),          # 木材の産地の認証
])
def test_no_mark_without_matching_evidence(certs, claim):
    # 確かめたことが無い品では、欄ごと出さない (「確認していません」と書かない)
    assert safety_words.view(_art(certs, claim)) is None


@pytest.mark.parametrize("notes, want", [
    ("対象年齢3歳以上、STマーク取得済み。", "STマーク取得済み"),
    ("安全基準EN71に適合する水性塗料を使用。", "安全基準EN71に適合する水性塗料を使用"),
    ("対象年齢1歳〜、CEマーク取得の記載あり。", "CEマーク取得"),
    ("ASTM・CPC等の安全基準を満たしていることが記載されている。", "ASTM・CPC等の安全基準を満たしている"),
    ("ST取得商品であることが明示されている。", "ST取得商品"),
    ("CEマークを取得しており、", "CEマークを取得している"),
    ("うつぶせ遊び 知育玩具 子供PSCマーク取得商品", "子供PSCマーク取得商品"),
])
def test_said_quotes_the_source_note(notes, want):
    a = _art([], urls=("https://www.eurobus.jp/?pid=1",))
    a["sources"][0]["notes"] = notes
    v = safety_words.view(a)
    assert v["marks"] == [] and v["said"] == {"text": want, "url": "https://www.eurobus.jp/?pid=1", "host": "eurobus.jp"}


@pytest.mark.parametrize("notes, url", [
    ("STマークは玩具安全基準に合格したおもちゃに付与される。", "https://shop.example/p"),        # 一般論
    ("STマークなど安全基準を満たす商品を扱っている。", "https://shop.example/p"),
    ("STマークの記載は見当たらない。", "https://shop.example/p"),
    ("STマーク基準相当。", "https://shop.example/p"),
    ("対象年齢3歳以上、ST。", "https://shop.example/p"),                                        # 名前だけ
    ("STマーク取得済み。", "https://www.toys.or.jp/st/"),                                       # 商品のページではない
    ("STマーク取得済み。", "https://www.amazon.co.jp/dp/B0OTHER123/"),                          # 別の商品
    ("食品衛生法の基準値を超える例が相次いでいる。", "https://shop.example/p"),
    ("STマークが確認できていないため購入時は注意。", "https://shop.example/p"),
    ("CEマークは確認されず。", "https://shop.example/p"),
    ("STマークを取得しているわけではない。", "https://shop.example/p"),
    ("上位モデルはSTマーク取得済み。", "https://shop.example/p"),                                # この商品のことではない
    ("欧米ではEN71やASTMが広く使われている。", "https://shop.example/p"),
    ("EN71に適合。", "https://www.amazon.co.jp/gp/product/B0OTHER123"),
])
def test_said_skips_what_is_not_about_this_item(notes, url):
    a = _art([], urls=(url,))
    a["sources"][0]["notes"] = notes
    assert safety_words.view(a) is None


def test_unsupported_praise_is_dropped_from_the_lead():
    def lead(text, words=None):
        a = {"narrative": {"lead": text}}
        safety_words.drop_unsupported_praise(a, words)
        return a["narrative"]["lead"]
    praise = "水性塗料の安全性も購入者から高く評価されています。"
    assert lead("積み木です。" + praise) == "積み木です。"
    assert lead("積み木です。" + praise, {"marks": [{"label": "STマーク"}]}) == "積み木です。" + praise
    assert lead(praise) == praise                                     # 冒頭が空になるときは残す
    for keep in ("楽天のレビューでも「軽い」と安全性が評価されています。", "安全性に配慮した角の丸い形です。"):
        assert lead("積み木です。" + keep) == "積み木です。" + keep
    safety_words.drop_unsupported_praise({"narrative": None}, None)


def test_missing_source_is_not_evidence():
    assert safety_words.view(_art(["ST"], "STマーク取得", urls=())) is None


def test_food_law_is_not_a_toy_mark():
    v = safety_words.view(_art(["食品衛生法"], "食品衛生法に適合した塗料"))
    assert v["marks"] == [] and v["food"]["host"] == "maker.example" and v["said"] is None


def test_broken_fields_do_not_raise():
    for a in ({}, {"product": None}, {"product": {"certifications": None}, "claims": None, "sources": None},
              {"product": {"certifications": ["ST"]}, "claims": ["STマーク"], "sources": ["x"]}):
        assert safety_words.view(a) is None and safety_words.mark_names(a) == []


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
    assert toy["ivs_score_100"] and "maker" in toy["ivs_axes"] and toy["safety_marks"] == ["STマーク"]


def test_search_index_has_keys_the_diagnosis_reads():
    # 診断・検索は /search.json、比較・お気に入りは /index.json を読む
    root = pathlib.Path(__file__).resolve().parents[2] / "hugo" / "layouts" / "_default"
    for name in ("index.json", "index.searchindex.json"):
        text = (root / name).read_text(encoding="utf-8")
        assert '"no_score"' in text and '"safety_marks"' in text and '"book_fun"' in text, name
