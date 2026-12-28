"""scripts/suggest_brand_taxonomy_additions.py unit tests (A-6, epic #1356)."""
from __future__ import annotations

from scripts.suggest_brand_taxonomy_additions import (
    DEFAULT_MAX_TOKENS_PER_QUERY,
    DEFAULT_MIN_IMPRESSIONS,
    covered_by_taxonomy,
    is_brand_like,
    load_rejected_terms,
    suggest,
    tokenize,
)


def _make_gsc(by_query):
    return {"by_query": by_query, "range": {"start": "2026-05-26", "end": "2026-06-01"}}


def test_tokenize_splits_whitespace_and_brackets():
    assert tokenize("レゴ デュプロ 2歳") == ["レゴ", "デュプロ", "2歳"]
    assert tokenize("「タカラトミー」(BANDAI)") == ["タカラトミー", "BANDAI"]


def test_tokenize_keeps_internal_hyphen_and_middle_dot():
    assert tokenize("Fisher-Price ベイブレード・X") == ["Fisher-Price", "ベイブレード・X"]


def test_is_brand_like_accepts_katakana_and_alpha():
    assert is_brand_like("レゴ", 2)
    assert is_brand_like("MODEROID", 3)
    assert is_brand_like("Fisher-Price", 3)
    assert is_brand_like("ベイブレードX", 3)


def test_is_brand_like_rejects_kanji_and_hiragana():
    assert not is_brand_like("おもちゃ", 3)
    assert not is_brand_like("知育玩具", 3)
    assert not is_brand_like("子供向け", 3)


def test_is_brand_like_rejects_too_short():
    assert not is_brand_like("X", 3)
    assert not is_brand_like("AB", 3)


def test_is_brand_like_rejects_pure_digits():
    assert not is_brand_like("12345", 3)


def test_covered_by_taxonomy_direct():
    assert covered_by_taxonomy("レゴ", {"レゴ", "lego"})


def test_covered_by_taxonomy_substring_both_ways():
    # taxonomy term contains token
    assert covered_by_taxonomy("lego", {"lego(レゴ)", "bandai"})
    # token contains taxonomy term
    assert covered_by_taxonomy("beybladex", {"beyblade"})


def test_covered_by_taxonomy_not_covered():
    assert not covered_by_taxonomy("ロンビー", {"バンダイ", "lego"})


def test_suggest_surfaces_unmatched_token():
    gsc = _make_gsc(by_query=[
        {"query": "ロンビー 知育", "impressions": 100, "clicks": 0, "ctr": 0.0, "position": 5.0},
    ])
    result = suggest(gsc, {"バンダイ", "lego"})
    tokens = [c["token"] for c in result["candidates"]]
    assert "ロンビー" in tokens


def test_suggest_skips_covered_brands():
    gsc = _make_gsc(by_query=[
        {"query": "レゴ デュプロ", "impressions": 200, "clicks": 1, "ctr": 0.005, "position": 5.0},
    ])
    result = suggest(gsc, {"レゴ", "デュプロ"})
    assert result["candidates"] == []


def test_suggest_skips_stopword_tokens():
    # "プログラミング" は stopword、フィルタされる
    gsc = _make_gsc(by_query=[
        {"query": "プログラミング おもちゃ", "impressions": 200, "clicks": 0, "ctr": 0.0, "position": 5.0},
    ])
    result = suggest(gsc, {"レゴ"})
    assert result["candidates"] == []


def test_suggest_skips_stopword_with_digit_suffix():
    # #8410: "youtube10425" は stopword "youtube" + 数字。ブランドではない
    gsc = _make_gsc(by_query=[
        {"query": "youtube10425", "impressions": 64, "clicks": 0, "ctr": 0.0, "position": 5.0},
        {"query": "Kiko10 おもちゃ", "impressions": 50, "clicks": 0, "ctr": 0.0, "position": 5.0},
    ])
    result = suggest(gsc, {"レゴ"})
    assert [c["token"] for c in result["candidates"]] == ["Kiko10"]


def test_suggest_skips_asin_query():
    # #10392: ASIN の丸ごと検索はブランドではない。B0 で始まる 10 文字以外は残す
    gsc = _make_gsc(by_query=[
        {"query": "b0hj75x3pn", "impressions": 23, "clicks": 0, "ctr": 0.0, "position": 5.0},
        {"query": "B0DFWQ6N2K 口コミ", "impressions": 12, "clicks": 0, "ctr": 0.0, "position": 5.0},
        {"query": "Kiko10 おもちゃ", "impressions": 50, "clicks": 0, "ctr": 0.0, "position": 5.0},
    ])
    result = suggest(gsc, {"レゴ"})
    assert [c["token"] for c in result["candidates"]] == ["Kiko10"]


def test_suggest_skips_beyblade_random_booster_vol_token():
    # #2644: "ランダムブースターvol" はベイブレードX の商品シリーズ名でブランドではない。
    # tokenizer は "." で分割するため "bx-50 ランダムブースターvol.11" は
    # "ランダムブースターvol" + "11" にトークン化される。stopword で reject される。
    gsc = _make_gsc(by_query=[
        {"query": "bx-50 ランダムブースターvol.11", "impressions": 21, "clicks": 0, "ctr": 0.0, "position": 5.0},
    ])
    result = suggest(gsc, set())
    tokens = [c["token"] for c in result["candidates"]]
    assert "ランダムブースターvol" not in tokens


def test_suggest_min_impressions_filter():
    gsc = _make_gsc(by_query=[
        {"query": "ロンビー", "impressions": 5, "clicks": 0, "ctr": 0.0, "position": 5.0},
    ])
    result = suggest(gsc, set())
    assert result["candidates"] == []


def test_suggest_aggregates_across_queries():
    gsc = _make_gsc(by_query=[
        {"query": "ロンビー 知育", "impressions": 100, "clicks": 0, "ctr": 0.0, "position": 5.0},
        {"query": "ロンビー レビュー", "impressions": 50, "clicks": 0, "ctr": 0.0, "position": 7.0},
    ])
    result = suggest(gsc, set())
    candidate = next(c for c in result["candidates"] if c["token"] == "ロンビー")
    assert candidate["impressions_sum"] == 150
    assert candidate["query_count"] == 2
    assert len(candidate["queries"]) == 2


def test_suggest_top_n_caps():
    by_query = [
        {"query": f"NewBrand{i}", "impressions": 100 - i, "clicks": 0, "ctr": 0.0, "position": 5.0}
        for i in range(20)
    ]
    result = suggest(_make_gsc(by_query), set(), top_n=3)
    assert len(result["candidates"]) == 3
    # 最も impressions の高い順
    assert result["candidates"][0]["impressions_sum"] == 100


def test_suggest_query_examples_cap():
    by_query = [
        {"query": f"Foo Brand{i}", "impressions": 50, "clicks": 0, "ctr": 0.0, "position": 5.0}
        for i in range(10)
    ]
    result = suggest(_make_gsc(by_query), set(), query_examples=3)
    foo = next(c for c in result["candidates"] if c["token"] == "Foo")
    assert len(foo["queries"]) == 3


def test_suggest_deduplicates_tokens_within_one_query():
    # 同一クエリ内で同 token が複数回出ても 1 回しか加算しない
    gsc = _make_gsc(by_query=[
        {"query": "ロンビー ロンビー ロンビー", "impressions": 80, "clicks": 0, "ctr": 0.0, "position": 5.0},
    ])
    result = suggest(gsc, set())
    candidate = next(c for c in result["candidates"] if c["token"] == "ロンビー")
    assert candidate["impressions_sum"] == 80
    assert candidate["query_count"] == 1


def test_default_min_impressions_is_ten():
    """brain#18: 20 では eligible が母数側で枯れていたため 10 へ。"""
    assert DEFAULT_MIN_IMPRESSIONS == 10


def test_suggest_min_impressions_boundary_is_inclusive():
    gsc = _make_gsc(by_query=[
        {"query": "ロンビー", "impressions": 10, "clicks": 0, "ctr": 0.0, "position": 5.0},
        {"query": "ピタリコ", "impressions": 9, "clicks": 0, "ctr": 0.0, "position": 5.0},
    ])
    result = suggest(gsc, set())
    assert result["eligible"] == 1
    assert [c["token"] for c in result["candidates"]] == ["ロンビー"]


def test_suggest_suppresses_query_yielding_many_new_tokens():
    """商品タイトル丸ごと検索は、ブランド 1 語 + ゴミ数語を一度に生む (brain#18)。"""
    gsc = _make_gsc(by_query=[
        {"query": "original brandname 30th anniversary tama space",
         "impressions": 45, "clicks": 0, "ctr": 0.0, "position": 5.0},
    ])
    result = suggest(gsc, set())
    assert result["candidates"] == []
    # eligible は母数の指標なので抑制しても減らさない (#5941 の判定に効くため)
    assert result["eligible"] == 1
    suppressed = result["suppressed_long_queries"]
    assert len(suppressed) == 1
    assert suppressed[0]["impressions"] == 45
    assert "brandname" in suppressed[0]["tokens"]


def test_suggest_keeps_query_just_under_the_cap():
    tokens = " ".join(f"Brand{i}" for i in range(DEFAULT_MAX_TOKENS_PER_QUERY - 1))
    gsc = _make_gsc(by_query=[
        {"query": tokens, "impressions": 30, "clicks": 0, "ctr": 0.0, "position": 5.0},
    ])
    result = suggest(gsc, set())
    assert len(result["candidates"]) == DEFAULT_MAX_TOKENS_PER_QUERY - 1
    assert result["suppressed_long_queries"] == []


def test_suggest_cap_counts_only_new_tokens():
    """既知ブランド / stopword は cap の勘定に入れない (長いだけの既知クエリを守る)。"""
    gsc = _make_gsc(by_query=[
        {"query": "レゴ デュプロ ランキング レビュー ピタリコ",
         "impressions": 30, "clicks": 0, "ctr": 0.0, "position": 5.0},
    ])
    result = suggest(gsc, {"レゴ", "デュプロ"})
    assert [c["token"] for c in result["candidates"]] == ["ピタリコ"]
    assert result["suppressed_long_queries"] == []


def test_suggest_skips_butter_squeeze_category_tokens():
    # #9362: 「バター スクイーズ」は商品カテゴリ名でブランドではない
    gsc = _make_gsc(by_query=[
        {"query": "バター スクイーズ どこに 売ってる", "impressions": 19, "clicks": 0, "ctr": 0.0, "position": 5.0},
    ])
    result = suggest(gsc, set())
    assert result["candidates"] == []


def test_suggest_skips_all_in_one_set_product_name_token():
    # #9860: 「BX-53 オールインワンセット」はベイブレードX の商品名でブランドではない
    gsc = _make_gsc(by_query=[
        {"query": "bx-53 オールインワンセット", "impressions": 19, "clicks": 0, "ctr": 0.0, "position": 5.0},
    ])
    result = suggest(gsc, set())
    # 型番 bx-53 は本番では taxonomy の部分一致で消える。ここでは語の除外だけを見る
    assert "オールインワンセット" not in [c["token"] for c in result["candidates"]]


def test_suggest_skips_digivice_revival_product_name_tokens():
    # #10907: 「デジヴァイス Ver.REVIVAL」はバンダイの商品名でブランドではない
    gsc = _make_gsc(by_query=[
        {"query": "デジヴァイス リバイバル 遊び方", "impressions": 11, "clicks": 0, "ctr": 0.0, "position": 5.0},
    ])
    result = suggest(gsc, set())
    assert result["candidates"] == []


def test_suggest_skips_bandai_product_name_tokens():
    # #12380: いずれもバンダイの玩具の商品名でブランドではない
    gsc = _make_gsc(by_query=[
        {"query": q, "impressions": 18, "clicks": 0, "ctr": 0.0, "position": 5.0}
        for q in ("スペシャルセット", "ライダーエグズセット02", "ショットボーンバックル")
    ])
    result = suggest(gsc, set())
    assert result["candidates"] == []


def test_suggest_skips_product_names_and_generic_words_12977():
    # #12977: 10 語とも登録済みブランドの商品名・商品の種類・キャラクター・季節の語でブランドではない
    words = ("シャインアルカナロッド", "バレットグリフォン", "トレーサー", "テンペラクレヨン", "エアー",
             "クリスマスプレゼント", "ハンドスピナー", "ポケットロボット", "ライバルランブルパック", "ブルーイ")
    gsc = _make_gsc(by_query=[
        {"query": q, "impressions": 18, "clicks": 0, "ctr": 0.0, "position": 5.0} for q in words
    ])
    assert suggest(gsc, set())["candidates"] == []


def test_suggest_skips_product_names_and_generic_words_13706():
    # #13706: 登録済みブランドの商品名と、セット名・カードの一般語でブランドではない
    words = ("スターター", "ブースター", "キュアアルカナスペシャルセット", "ピクチューブ")
    gsc = _make_gsc(by_query=[
        {"query": q, "impressions": 18, "clicks": 0, "ctr": 0.0, "position": 5.0} for q in words
    ])
    assert suggest(gsc, set())["candidates"] == []


def test_suggest_skips_sound_book_14598():
    # #14598: 音の出る絵本の種類の名前で、ブランドではない
    gsc = _make_gsc(by_query=[
        {"query": "サウンドブック", "impressions": 18, "clicks": 0, "ctr": 0.0, "position": 5.0}
    ])
    assert suggest(gsc, set())["candidates"] == []


def test_suggest_skips_rejected_brand_exact_match_only():
    # #9362: 供給側で却下済みの brand (Ghbunuz) は大小無視の完全一致で落とす。
    # 部分一致では落とさない (短い却下名が別ブランドを巻き込まないように)
    gsc = _make_gsc(by_query=[
        {"query": "ghbunuz", "impressions": 10, "clicks": 0, "ctr": 0.0, "position": 5.0},
        {"query": "ghbunuzmax", "impressions": 10, "clicks": 0, "ctr": 0.0, "position": 5.0},
    ])
    result = suggest(gsc, set(), rejected_terms={"ghbunuz"})
    assert [c["token"] for c in result["candidates"]] == ["ghbunuzmax"]
    assert result["params"]["rejected_term_count"] == 1


def test_load_rejected_terms_lowercases_and_tolerates_missing(tmp_path):
    path = tmp_path / "brand_rejected.yaml"
    path.write_text(
        "rejected:\n  - brand: Ghbunuz\n    category: unverifiable_oem\n  - category: mismatch\n",
        encoding="utf-8",
    )
    assert load_rejected_terms(path) == {"ghbunuz"}
    assert load_rejected_terms(tmp_path / "missing.yaml") == set()
