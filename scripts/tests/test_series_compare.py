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
