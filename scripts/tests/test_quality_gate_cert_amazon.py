"""認証 (ST) の裏付け: Amazon の商品データの明記と、認証の記述に触れない変更の扱い。

2026-12-26: 定価の FAQ を足すだけの PR が、商品名に「玩具安全基準合格 STマーク認証」とある
商品 (B0009J58TU) の ST の裏付け不足で落ちた。
"""
from __future__ import annotations

import copy
import json
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import quality_gate as qg  # noqa: E402

ASIN = "B0XXXXXXXX"
BLOG = "https://example.com/blog"
AMAZON = f"https://www.amazon.co.jp/dp/{ASIN}/"


def _article(cert="ST", url=BLOG):
    return {
        "slug": f"2026-12-26-{ASIN}",
        "product": {"asin": ASIN, "certifications": [cert]},
        "claims": [{"claim": f"{cert}マーク認証を取得", "supporting_source_ids": ["s1"]}],
        "sources": [{"id": "s1", "url": url}],
        "faq": [{"question": "安全ですか？", "answer": "STマーク付きです。角も丸い形です。"}],
    }


def _raw(root, title, features=()):
    d = root / ASIN
    d.mkdir(parents=True, exist_ok=True)
    (d / "amazon.json").write_text(
        json.dumps({"asin": ASIN, "item": {"title": title, "features": list(features)}}),
        encoding="utf-8")


@pytest.fixture
def page(monkeypatch):
    """出典のページ。開いた URL を残す。"""
    opened = []

    def fake(url, **_):
        opened.append(url)
        return "認証の話は無いページ"
    monkeypatch.setattr(qg, "_fetch_url_text", fake)
    return opened


def test_amazon_title_backs_st(tmp_path, page):
    _raw(tmp_path, "トミカ 3歳以上 玩具安全基準合格 STマーク認証 TOMICA")
    assert qg.check_cert_sources_content(_article(), per_asin_root=tmp_path).passed
    assert page == []


def test_amazon_features_back_st(tmp_path, page):
    _raw(tmp_path, "つみき", ["対象年齢: 3歳から", "STマーク取得。電池なし"])
    assert qg.check_cert_sources_content(_article(), per_asin_root=tmp_path).passed


@pytest.mark.parametrize("title", [
    "STマーク取得 電池なし",
    "STマーク認証済み、角がない形",
    "つみき【ST基準適合】ベビー用",
    "玩具安全基準合格 STマーク認証",
])
def test_distant_negation_does_not_cancel_st(tmp_path, page, title):
    _raw(tmp_path, title)
    assert qg.check_cert_sources_content(_article(), per_asin_root=tmp_path).passed


@pytest.mark.parametrize("title", [
    "STマーク認証を取得していません",
    "STマークは付いていません",
    "STマークは確認できません",
    "STマーク未確認",
    "STマーク不合格",
    "非STマーク品",
    "日本玩具協会 会員の会社の商品",
    "トミカ 白バイ",
    "STマークなし 海外版",
    "STマークの取得はありません",
    "ST基準相当の検査済み",
    "欧米の玩具安全基準に合格",
    "ASTM F963 適合",
])
def test_amazon_without_clear_st_still_fails(tmp_path, page, title):
    _raw(tmp_path, title)
    assert not qg.check_cert_sources_content(_article(), per_asin_root=tmp_path).passed
    assert page == [BLOG]


def test_missing_amazon_data_still_fails(tmp_path, page):
    assert not qg.check_cert_sources_content(_article(), per_asin_root=tmp_path).passed


def test_other_certs_are_not_backed_by_amazon(tmp_path, page):
    _raw(tmp_path, "木のおもちゃ CEマーク CE認証")
    assert not qg.check_cert_sources_content(_article("CE"), per_asin_root=tmp_path).passed


def test_certifications_accepts_amazon_page_only_with_stated_st(tmp_path):
    art = _article(url=AMAZON)
    assert not qg.check_certifications(art, tmp_path).passed
    _raw(tmp_path, "トミカ STマーク認証")
    assert qg.check_certifications(art, tmp_path).passed
    # 楽天だけ・出典なしは、Amazon のデータがあっても通さない
    assert not qg.check_certifications(
        _article(url="https://item.rakuten.co.jp/x/1/"), tmp_path).passed
    art["claims"][0]["supporting_source_ids"] = []
    assert not qg.check_certifications(art, tmp_path).passed


def test_unrelated_change_skips_recheck(tmp_path, page):
    base = _article()
    art = copy.deepcopy(base)
    art["faq"].insert(0, {"question": "定価は？", "answer": "定価の目安は594円（税込）です。"})
    art["sources"].append({"id": "s2", "url": "https://www.yodobashi.com/product/1/"})
    assert qg.check_cert_sources_content(art, per_asin_root=tmp_path, base=base).passed
    assert page == []


@pytest.mark.parametrize("change", [
    lambda a: a["faq"][0].update(answer="STマークとSG基準に合格。"),
    lambda a: a["claims"][0].update(claim="STマーク認証を2005年に取得"),
    lambda a: a["product"].update(asin="B0YYYYYYYY"),
    lambda a: a["sources"][0].update(url="https://example.com/other"),
    lambda a: a["faq"].append({"question": "欧州は？", "answer": "EN71に適合します。"}),
])
def test_changed_cert_statement_is_rechecked(tmp_path, page, change):
    base = _article()
    art = copy.deepcopy(base)
    change(art)
    assert not qg.check_cert_sources_content(art, per_asin_root=tmp_path, base=base).passed


def test_newly_declared_cert_is_rechecked(tmp_path, page):
    base = _article()
    base["product"]["certifications"] = []
    assert not qg.check_cert_sources_content(_article(), per_asin_root=tmp_path, base=base).passed


@pytest.mark.parametrize("bad", [
    {}, {"product": None}, {"product": {"certifications": "ST"}, "claims": "x", "sources": 1},
    {"claims": [{"claim": "ST", "supporting_source_ids": 1}, 3], "sources": [None, {"id": []}],
     "product": {"asin": 1, "certifications": ["ST", None]}},
])
def test_cert_statements_survives_malformed_article(bad):
    qg._cert_statements(bad)


def test_load_base(tmp_path):
    (tmp_path / "a.json").write_text('{"slug": "a"}', encoding="utf-8")
    (tmp_path / "bad.json").write_text("{", encoding="utf-8")
    assert qg._load_base(str(tmp_path), "a.json") == {"slug": "a"}
    assert qg._load_base(str(tmp_path), "bad.json") is None
    assert qg._load_base(str(tmp_path), "new.json") is None
    assert qg._load_base(None, "a.json") is None


def test_workflow_passes_base_versions():
    wf = (ROOT.parent / ".github/workflows/04-validate-article-pr.yml").read_text(encoding="utf-8")
    assert '--base-src "$tmp_base/"' in wf


# --- ST 以外 (2026-12-27)。特長の文に合格・取得と書いてあるときだけ ---

@pytest.mark.parametrize("cert,feature", [
    ("CE", "安全基準：CEマーク"),
    ("CE", "EUの安全性能基準CEを取得し、宮崎県で作る"),
    ("CE", "【安全基準】ヨーロッパの安全基準EN71「CE」および日本の食品衛生法合格"),
    ("食品衛生法", "日本の食品衛生法の試験に合格し、安全基準を満たしております"),
    ("食品衛生法", "食品衛生法クリア済"),
    ("ASTM", "安全基準 :CE ASTMアメリカ EN71ヨーロッパ"),
])
def test_feature_backs_other_certs(tmp_path, cert, feature):
    _raw(tmp_path, "つみき", [feature])
    assert cert in qg._amazon_feature_certs(_article(), tmp_path)


@pytest.mark.parametrize("cert,feature", [
    ("食品衛生法", "食品衛生法に準じた安全な塗料を使用しています"),
    ("食品衛生法", "食品衛生法の検査には合格していません"),
    ("CE", "CEマークは未取得です"),
    ("CE", "SPACE ロケットの適合パーツ"),
    ("EN71", "EN71相当の検査に合格"),
    ("食品衛生法", "【安全基準】食品衛生法に準じた塗料・STマーク取得済み"),
    ("CE", "CEと違い、日本のSTマーク合格品"),
    ("CE", "CE認証なし"),
    ("EN71", "EN71は未記載だが、STマークを取得済み"),
    ("ASTM", "ASTMではなく、欧州EN71認証を取得"),
])
def test_feature_without_clear_pass_is_not_evidence(tmp_path, cert, feature):
    _raw(tmp_path, "つみき", [feature])
    assert cert not in qg._amazon_feature_certs(_article(), tmp_path)


def test_other_certs_in_title_are_not_evidence(tmp_path):
    _raw(tmp_path, "知育玩具 CE EN71 ASTM 食品衛生法合格")
    assert qg._amazon_feature_certs(_article(), tmp_path) == set()


def test_other_certs_do_not_relax_sales_only_rule(tmp_path):
    """特長の明記は、非販売の出典を 1 件は挙げる決まり (#313) の代わりにはならない。"""
    _raw(tmp_path, "つみき", ["安全基準：CEマーク"])
    assert "CE" not in qg._amazon_stated_certs(_article(), tmp_path)


def test_spanish_ce_marking_counts_as_ce(monkeypatch):
    """海外の販売店のページは CE を「marcado CE」と書く (scubastore.com・レゴ 60454)。"""
    data = {
        "product": {"certifications": ["CE"]},
        "claims": [{"claim": "CEを満たした品質", "supporting_source_ids": ["s1"]}],
        "sources": [{"id": "s1", "url": "https://shop.example.com/p"}],
    }
    monkeypatch.setattr(qg, "_fetch_url_text", lambda *a, **k: "El producto dispone de marcado CE/UCKA.")
    assert qg.check_cert_sources_content(data).score == 1.0
    monkeypatch.setattr(qg, "_fetch_url_text", lambda *a, **k: "El producto no indica nada.")
    assert not qg.check_cert_sources_content(data).passed
