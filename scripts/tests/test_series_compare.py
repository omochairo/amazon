"""series_compare (navi-brain#211 R2〜R4) のテスト。"""
import json
import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import series_compare as sc  # noqa: E402

CFG = sc.SERIES_COMPARE["cmp-kotobazukan"]
A = ["B0CD1B5NLW", "B0FC247M52", "B0H2LJW3N2", "B096BWCYKK"]


def test_model_of_order_and_require():
    assert sc.model_of("アンパンマン もっと知りたい！ことばずかんPremium & ものしりずかん 大集合セット", CFG) \
        == "Premium & ものしりずかん 大集合セット"
    assert sc.model_of("ことばずかん15周年記念BOX", CFG) == "15周年記念BOX"
    assert sc.model_of("アンパンマンことばずかん３０００", CFG) == "ことばずかん3000"  # 全角数字も
    assert sc.model_of("アンパンマンことばずかんPremium", CFG) == "ことばずかんPremium"
    assert sc.model_of("アンパンマン おしゃべりパソコン Premium", CFG) is None  # シリーズの語が無い


def _narr(**over):
    n = {
        "lead": "あ" * 100,
        "choose": [{"asin": a, "when": w, "why": "い" * 40}
                   for a, w in zip(A, ["3歳でセットで長く遊びたい家庭", "限定の特別仕様を贈りたい家庭",
                                       "ことばの出始めから長く学びたい子", "付属品のそろった構成で始めたい家庭"])],
        "axes": [{"label": "構成", "values": {a: v for a, v in zip(A, ["セット", "BOX", "本体", "本体とポスター"])}},
                 {"label": "中身", "values": {a: v for a, v in zip(A, ["図鑑", "音声", "3000の言葉", "二語文"])}}],
        "same_points": ["電池は別売り"],
        "upgrade": "セットを選ぶ境目",
        "not_for": ["静かな場所"],
        "faq": [{"q": "質問あ", "a": "答えあ"}, {"q": "質問い", "a": "答えい"}],
    }
    n.update(over)
    return n


NAMES = ["ことばずかん3000", "15周年記念BOX"]


def test_validate_ok():
    assert sc.validate(_narr(), A, NAMES) == []


def test_validate_requires_every_product_in_choose():
    errs = sc.validate(_narr(choose=_narr()["choose"][:3]), A, NAMES)
    assert any("every product" in e for e in errs)


def test_validate_needs_two_differing_axes():
    same = {a: "同じ" for a in A}
    errs = sc.validate(_narr(axes=[{"label": "電池", "values": same}, _narr()["axes"][0]]), A, NAMES)
    assert any("axes differ" in e for e in errs)


def test_validate_rejects_price_hype_and_unknown_numbers():
    n = _narr(lead="価格は5,000円で最強です。" + "あ" * 90)
    errs = sc.validate(n, A, NAMES)
    assert any("price amount" in e for e in errs)
    assert any("hype" in e for e in errs)
    n = _narr(upgrade="12種類の図鑑がつきます")
    assert any("number '12'" in e for e in sc.validate(n, A, NAMES))
    n = _narr(upgrade="3000の言葉と1.5歳から")  # 商品名の数字と年齢は可
    assert sc.validate(n, A, NAMES) == []


def _rec(asin, name, score, price=5000, avail="在庫あり。"):
    return SimpleNamespace(asin=asin, name=name, ivs_score=score, ivs_100=int(score * 20), best_price=price,
                           best_platform="Amazon", availability=avail, image=None, amazon_url=None,
                           age_min_months=18)


def _setup(tmp_path, monkeypatch, recs_names):
    monkeypatch.setattr("ip_hubs._amazon_item", lambda d, a: {"title": recs_names[a]})
    raw = {a: {"product": {"name": n}} for a, n in recs_names.items()}
    return raw


def test_build_payload_dedupes_same_model_and_drops_equal_columns(tmp_path, monkeypatch):
    names = {"B0CD1B5NLW": "ことばずかんPremium & ものしりずかん 大集合セット", "B0FC247M52": "ことばずかん15周年記念BOX",
             "B0H2LJW3N2": "アンパンマンことばずかん3000", "B096BWCYKK": "アンパンマンことばずかんPremium",
             "B0DUPDUP01": "アンパンマンことばずかんPremium 別出品"}
    raw = _setup(tmp_path, monkeypatch, names)
    recs = [_rec(a, n, 4.0 if a != "B0DUPDUP01" else 3.0) for a, n in names.items()]
    nd = tmp_path / "n"
    nd.mkdir()
    (nd / "cmp-kotobazukan.json").write_text(json.dumps(_narr(), ensure_ascii=False), encoding="utf-8")
    p = sc.build_payload("cmp-kotobazukan", recs, raw, {}, per_asin_dir=tmp_path, generated_at="t",
                         narrative_dir=nd)
    assert [e["asin"] for e in p["items"]] == A  # 別出品 (点数の低い方) は入らない
    labels = [c["label"] for c in p["compare_page"]["columns"]]
    assert "対象年齢" not in labels  # 全部 18 ヶ月なので出さない
    assert labels == ["構成", "中身"]


def test_build_payload_empty_when_too_few_in_stock_or_bad_narrative(tmp_path, monkeypatch):
    names = {"B0H2LJW3N2": "アンパンマンことばずかん3000", "B096BWCYKK": "アンパンマンことばずかんPremium"}
    raw = _setup(tmp_path, monkeypatch, names)
    recs = [_rec("B0H2LJW3N2", names["B0H2LJW3N2"], 4.0),
            _rec("B096BWCYKK", names["B096BWCYKK"], 4.0, price=0)]
    p = sc.build_payload("cmp-kotobazukan", recs, raw, {}, per_asin_dir=tmp_path, generated_at="t",
                         narrative_dir=tmp_path)
    assert p["items"] == [] and "in_stock" in p["skipped"]
    recs[1].best_price = 4000
    p = sc.build_payload("cmp-kotobazukan", recs, raw, {}, per_asin_dir=tmp_path, generated_at="t",
                         narrative_dir=tmp_path / "none")
    assert p["items"] == [] and p["skipped"] == "no narrative"


def test_committed_narrative_shape():
    path = os.path.join(os.path.dirname(__file__), "..", "..", "data", "series_compare", "cmp-kotobazukan.json")
    n = json.load(open(path, encoding="utf-8"))
    assert sorted(c["asin"] for c in n["choose"]) == sorted(A)


def test_compare_url_for():
    assert sc.compare_url_for("アンパンマンことばずかん3000")["url"] == "/kotobazukan-hikaku/"
    assert sc.compare_url_for("アンパンマン おしゃべりパソコン") is None


def test_compare_url_for_marks_software_as_extra():
    soft = sc.compare_url_for("セガフェイブ DREAM SWITCH（ドリームスイッチ）専用ソフト それいけ！ アンパンマン おやすみシリーズ1")
    assert soft["url"] == "/dreamswitch-hikaku/" and soft["is_extra"] is True
    body = sc.compare_url_for("DREAM SWITCH (ドリームスイッチ) ベーシックセット")
    assert body["url"] == "/dreamswitch-hikaku/" and not body.get("is_extra")
    assert sc.compare_url_for("ドリームスイッチ 専用ソフト 収納ケース") is None


def test_committed_narrative_passes_validate():
    path = os.path.join(os.path.dirname(__file__), "..", "..", "data", "series_compare", "cmp-kotobazukan.json")
    n = json.load(open(path, encoding="utf-8"))
    names = [m["label"] for m in CFG["models"]]
    assert sc.validate(n, A, names) == []


def test_validate_does_not_crash_on_broken_shapes():
    for bad in (_narr(choose=["x"]), _narr(axes=[{"label": "a", "values": ["x"]}]), _narr(faq=[{"q": 1, "a": 2}]),
                _narr(choose=[{"asin": A[0], "when": 1, "why": 2}])):
        assert sc.validate(bad, A, NAMES)  # 例外を出さず、違反として返す


def test_exclude_accessories():
    assert sc.model_of("ことばずかんPremium 専用 保護フィルム", CFG) is None
    assert sc.model_of("ことばずかん3000 互換 ペン", CFG) is None


def test_in_stock_uses_best_platform():
    r = _rec("B0X", "x", 4.0, price=5000, avail="現在在庫切れです。")
    r.best_platform = "楽天市場"
    assert sc._in_stock(r) is True
    r.best_platform = "Amazon"
    assert sc._in_stock(r) is False


# --- 見た目の部品 (K 2026-12-07) ---------------------------------------------------------
def test_pros_cons_drop_price_and_stock_words():
    raw = {"product": {"pros": ["3000語を収録", "コスパが良い", "長く遊べる"],
                       "cons": ["価格が比較的高め", "Amazonで在庫切れになりやすい", "電池が別売り"]}}
    assert sc._pros_cons(raw) == (["3000語を収録", "長く遊べる"], ["電池が別売り"])


def test_video_needs_series_word_and_is_not_repeated():
    raw = {"youtube_embeds": [{"url": "https://www.youtube.com/watch?v=AAAAAAAAAAA", "title": "別の商品の動画"},
                              {"url": "https://youtu.be/BBBBBBBBBBB", "title": "ことばずかん PV"}]}
    used: set = set()
    assert sc._video(raw, CFG["require"], used) == {"id": "BBBBBBBBBBB", "title": "ことばずかん PV"}
    assert sc._video(raw, CFG["require"], used) is None  # 同じ動画を 2 つの型で出さない


def test_price_cards_borrowed_from_post_without_shortcodes(tmp_path):
    md = ("---\ntitle: x\n---\n本文\n<div class=\"price-cta-grid\">\n"
          "<div class=\"price-card\"><a class=\"link-report-flag\" href=\"#\">🚩</a>"
          "<div class=\"price-card-label\">Amazon</div>{{< sale_notice_inline shop=\"amazon\" >}}"
          "<a class=\"price-card-cta price-card-cta--amazon\" href=\"https://www.amazon.co.jp/dp/B0H2LJW3N2/\">見る</a></div>\n"
          "</div>\n<p>後ろ</p>\n")
    (tmp_path / "2026-09-12-B0H2LJW3N2.md").write_text(md, encoding="utf-8")
    html = sc._price_cards("B0H2LJW3N2", tmp_path)
    assert html.startswith('<div class="price-cta-grid">') and html.endswith("</div>")
    assert "{{" not in html and "link-report-flag" not in html and "後ろ" not in html
    assert sc._price_cards("B0XXXXXXXX", tmp_path) is None


def test_omcha_prefers_series_titles_and_fills_to_two(tmp_path):
    def put(asin, items):
        (tmp_path / asin).mkdir()
        (tmp_path / asin / "omcha_related.json").write_text(json.dumps({"items": items}, ensure_ascii=False),
                                                            encoding="utf-8")
    put(A[0], [{"url": "https://omcha.jp/a/", "title": "ブロック比較", "thumbnail": "t", "score": 50},
               {"url": "https://omcha.jp/b/", "title": "ことばずかん徹底比較", "thumbnail": "t", "score": 10}])
    put(A[1], [{"url": "https://omcha.jp/b/", "title": "ことばずかん徹底比較", "thumbnail": "t", "score": 10},
               {"url": "https://omcha.jp/c/", "title": "年齢別ガイド", "thumbnail": "t", "score": 30},
               {"url": "https://omcha.jp/old/", "title": "旧スキーマ"}])
    got = sc._omcha(A[:2], tmp_path, CFG["require"])
    assert [g["url"].split("?")[0] for g in got] == ["https://omcha.jp/b/", "https://omcha.jp/a/"]


def test_score_bars_only_axes_that_differ():
    recs = [("A", SimpleNamespace(ivs_axes={"education": 4.4, "longevity": 3.6, "safety": 4.7, "cost_performance": 4.4})),
            ("B", SimpleNamespace(ivs_axes={"education": 3.4, "longevity": 3.6, "safety": 4.7, "cost_performance": 4.4}))]
    bars, same = sc._score_bars(recs)
    assert [b["label"] for b in bars] == ["📚 知育効果"]
    assert bars[0]["rows"][0]["top"] is True and bars[0]["rows"][1]["color"] == 2
    assert len(same) == 3


def test_price_cards_rejects_unbalanced_block(tmp_path):
    md = ('<div class="price-cta-grid">\n<div class="price-card"><a class="price-card-cta" href="#">x</a>\n'
          '</div>\n<p>次の節</p></div>\n')
    (tmp_path / "2026-01-01-B0H2LJW3N2.md").write_text(md, encoding="utf-8")
    assert sc._price_cards("B0H2LJW3N2", tmp_path) is None  # 開き 2・閉じ 1 で切れたら出さない


def test_attach_media_isolates_failures(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("x")
    monkeypatch.setattr(sc, "_gallery", boom)
    rec = _rec(A[2], "アンパンマンことばずかん3000", 4.0)
    rec.ivs_axes = {}
    e = {"asin": A[2]}
    raw = {A[2]: {"product": {"pros": ["長く遊べる"], "cons": []}}}
    sc._attach_media([e], [("ことばずかん3000", rec)], raw, CFG, per_asin_dir=tmp_path, posts_dir=tmp_path)
    assert "gallery" not in e and e["pros"] == ["長く遊べる"]  # 画像が取れなくても良いところは出る


# --- 2 本目: ドリームスイッチ (出典つきの事実・別売りソフト) ---------------------------------
DS = sc.SERIES_COMPARE["cmp-dreamswitch"]


def test_dreamswitch_models_and_software_excluded():
    assert sc.model_of("セガフェイブ(SEGA FAVE) DREAM SWITCH (ドリームスイッチ) ベーシックセット", DS) == "ベーシックセット（新モデル）"
    assert sc.model_of("セガトイズ 動く絵本 プロジェクター ドリームスイッチ ( Dream Switch )", DS) == "初代ドリームスイッチ"
    assert sc.model_of("DREAM SWITCH（ドリームスイッチ）専用ソフト それいけ！アンパンマン", DS) is None  # ソフトは型ではない


def test_extra_fact_numbers_are_allowed_only_when_given():
    asins = ["B0FL79TDTY", "B07H3NK2S9"]
    n = _narr(choose=[{"asin": asins[0], "when": "車でも使いたい家庭", "why": "い" * 40},
                      {"asin": asins[1], "when": "本体だけで始めたい子", "why": "う" * 40}],
              axes=[{"label": "内蔵", "values": {asins[0]: "内蔵36種", asins[1]: "62コンテンツ"}},
                    {"label": "同梱", "values": {asins[0]: "ソフト1本", asins[1]: "SDカード"}}])
    names = ["ベーシックセット（新モデル）", "初代ドリームスイッチ"]
    assert any("number '36'" in e for e in sc.validate(n, asins, names))
    assert sc.validate(n, asins, names + sc._extra_fact_texts(DS)) == []


def test_omcha_section_dropped_when_nothing_relevant(tmp_path):
    (tmp_path / "B0X").mkdir()
    (tmp_path / "B0X" / "omcha_related.json").write_text(json.dumps({"items": [
        {"url": "https://omcha.jp/x/", "title": "くもんの巧緻性トレーニング", "thumbnail": "t", "score": 9}]},
        ensure_ascii=False), encoding="utf-8")
    assert sc._omcha(["B0X"], tmp_path, DS["require"]) == []


def test_video_falls_back_to_per_asin_cache(tmp_path):
    (tmp_path / "B07H3NK2S9").mkdir()
    (tmp_path / "B07H3NK2S9" / "youtube.json").write_text(json.dumps({"items": [
        {"title": "動く絵本プロジェクター『Dream Switch』", "url": "https://www.youtube.com/watch?v=_9MFvjGIdLY"}]},
        ensure_ascii=False), encoding="utf-8")
    v = sc._video({}, DS["require"], set(), asin="B07H3NK2S9", per_asin_dir=tmp_path)
    assert v and v["id"] == "_9MFvjGIdLY"


def test_committed_dreamswitch_narrative_passes_validate():
    path = os.path.join(os.path.dirname(__file__), "..", "..", "data", "series_compare", "cmp-dreamswitch.json")
    n = json.load(open(path, encoding="utf-8"))
    names = [m["label"] for m in DS["models"]] + sc._extra_fact_texts(DS)
    assert sc.validate(n, ["B0FL79TDTY", "B07H3NK2S9"], names) == []


def test_dreamswitch_first_gen_excludes_character_editions():
    assert sc.model_of("ディズニー&ピクサーキャラクターズ 動く絵本プロジェクター ドリームスイッチ", DS) is None
    assert sc.model_of("動く絵本プロジェクター ドリームスイッチ2", DS) is None


def test_extras_skip_accessories_and_models(tmp_path, monkeypatch):
    names = {"B0S1": "DREAM SWITCH 専用ソフト アンパンマン", "B0S2": "ドリームスイッチ 専用ソフト 収納ケース",
             "B0S3": "ドリームスイッチ ベーシックセット 専用ソフト付き"}
    monkeypatch.setattr("ip_hubs._amazon_item", lambda d, a: {"title": names[a]})
    raw = {a: {"product": {"name": n}} for a, n in names.items()}
    recs = [_rec(a, n, 4.0) for a, n in names.items()]
    got = sc._extras(DS, recs, raw, {}, tmp_path)
    assert [e["asin"] for e in got] == ["B0S1"]
