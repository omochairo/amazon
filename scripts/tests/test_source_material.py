"""書き手に渡す本文の抜き出し (navi-brain#287): 段落の読み方と、別の商品・案内文を混ぜないこと。"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import build_jules_prompt as bjp  # noqa: E402
import source_pages as sp  # noqa: E402

PAGE = """<html><head><title>AOTP-49 ブランカー</title></head><body>
<nav><p>メニューの案内文です。ここは読みません。</p></nav>
<div><a href="/x">関連する商品の長いリンクだけの段落です。</a></div>
<h1>新商品が登場</h1>
<h2>AOTP-49 ブランカー</h2>
<p>ブランカーはスーパーカーからロボットに変形する歴戦の戦士です。</p>
<p>付属のピースメーカーは武器モードで装備できます。価格は4,950円です。</p>
<p>※小さな部品の誤飲にご注意ください。</p>
<h2>AOTP-50 ジョイライド</h2>
<p>ジョイライドはレーシングバギーから変形する戦士です。</p>
<footer><p>フッターの案内文です。ここも読みません。</p></footer>
</body></html>"""
TOKENS = ["AOTP-49", "ブランカー"]


def test_material_keeps_own_section_only():
    text = sp.material(sp.text_blocks(PAGE), TOKENS, TOKENS, 1000)
    assert "歴戦の戦士" in text and "武器モードで装備できます" in text
    for other in ("ジョイライド", "メニュー", "フッター", "リンクだけ", "4,950円", "誤飲"):
        assert other not in text


def test_material_limit_and_dedupe():
    blocks = sp.text_blocks(PAGE)
    short = sp.material(blocks, TOKENS, TOKENS, 40)
    assert 0 < len(short) <= 40
    seen: set = set()
    assert sp.material(blocks, TOKENS, TOKENS, 1000, seen)
    assert sp.material(blocks, TOKENS, TOKENS, 1000, seen) == ""


def test_material_without_anchor_is_empty():
    assert sp.material(sp.text_blocks(PAGE), TOKENS, ["無い語"], 1000) == ""
    assert sp.material((), TOKENS, TOKENS, 1000) == ""


def test_wrapped_lines_are_joined():
    blocks = sp.text_blocks("<p>レアの一台は、中心から傘の形に広がる</p><p>刃と金属の軸を組み合わせたスタミナ型。</p>")
    assert len(blocks) == 1


def test_fetch_excerpts_collects_blocks_for_readable_pages(monkeypatch):
    monkeypatch.setattr(bjp, "_amazon_item", lambda a: {"title": "ブランカー AOTP-49"})
    monkeypatch.setattr(bjp, "_trial_book", lambda a: None)
    blocks = sp.text_blocks(PAGE)
    pages = {"https://a.example/1": sp.Page("ok", 200, "AOTP-49 の話", blocks=blocks),
             "https://a.example/2": sp.Page("ok", 200, "AOTP-49", shop=True, blocks=blocks)}
    got: dict = {}
    bjp._fetch_excerpts("B0TEST", list(pages), fetch=lambda u, timeout=None: pages[u], page_blocks=got)
    assert list(got) == ["https://a.example/1"]  # 通販ページの本文は材料にしない


def test_materials_budget_and_aggregator_last(monkeypatch):
    monkeypatch.setattr(bjp, "_trial_book", lambda a: None)
    monkeypatch.setattr(bjp, "rare_tokens", lambda a: {"ブランカー"})
    monkeypatch.setattr(bjp, "_catalog_token_df", lambda: {"ブランカー": 1})
    urls = ["https://kakaku.com/item/1", "https://a.example/1"]
    monkeypatch.setattr(bjp, "citable_urls", lambda c, e: urls)
    excerpts = {u: ("ok", "短い", TOKENS, 200) for u in urls}
    body = "".join(f"<p>ブランカーの説明その{i}です。変形の手順がとても細かく作られています。</p>" for i in range(80))
    blocks = {u: sp.text_blocks(body.replace("説明", f"説明{n}")) for n, u in enumerate(urls)}
    out = bjp._materials({"asin": "B0TEST"}, excerpts, blocks)
    assert list(out) == ["https://a.example/1", "https://kakaku.com/item/1"]
    assert len(out["https://a.example/1"]) <= bjp._MATERIAL_PER_SOURCE
    assert len(out["https://kakaku.com/item/1"]) <= bjp._MATERIAL_AGGREGATOR_LIMIT
    assert sum(map(len, out.values())) <= bjp._MATERIAL_PER_ARTICLE


def test_anchor_prefers_product_name_over_series_name(monkeypatch):
    monkeypatch.setattr(bjp, "_catalog_token_df", lambda: {"インセクトワールド": 3, "キングビートル": 1})
    rare = {"インセクトワールド", "キングビートル"}
    hits = ["インセクトワールド", "キングビートル"]
    assert bjp._material_anchors(hits, rare, hits) == ["キングビートル"]
    # シリーズ名しか無いページは、ほかの出典に商品名があれば起点を持たない
    assert bjp._material_anchors(["インセクトワールド"], rare, hits) == []


def test_linked_heading_of_another_product_ends_the_section():
    html = ("<h2>BX-10 の紹介</h2><p>BX-10 は回転が長く続く一台として作られています。</p>"
            "<h3><a href='/x'>BX-100 の紹介</a></h3><p>こちらは別の台で、攻撃に向いた形をしています。</p>")
    text = sp.material(sp.text_blocks(html), ["BX-10"], ["BX-10"], 1000)
    assert "長く続く" in text and "別の台" not in text


def test_unclosed_link_in_nav_does_not_hide_the_body():
    html = "<nav><a href='/a'>メニュー</nav><p>ブランカーはスーパーカーからロボットに変形する戦士です。</p>"
    assert [t for t, _ in sp.text_blocks(html)] == ["ブランカーはスーパーカーからロボットに変形する戦士です。"]


def test_codes_match_on_word_boundary():
    assert not sp._has("SS-12", "SS-120 の話")
    assert sp._has("SS-12", "新作のss-12です")


MOUNT = "AKASO 吸盤マウント カメラ用 スマホホルダー GoPro Hero 13/12、EK7000/Braveシリーズ対応"


def test_compat_models():
    assert bjp._compat_models(MOUNT) == {"EK7000"}
    assert bjp._compat_models("クリップマウント 対応 insta360 x6") == {"insta360"}
    # 自分の型番は、後ろに別の「対応」があっても対応機種にしない
    assert bjp._compat_models("ナーフ N1ダーツ対応ブラスター G1120 正規品") == set()
    assert bjp._compat_models("トイカメラ SDカード対応 AN-DC005 (ホワイト)") == set()


def _match(monkeypatch, title, hits, rare, url="https://a.example/1", snip="", **cand):
    monkeypatch.setattr(bjp, "_trial_book", lambda a: None)
    monkeypatch.setattr(bjp, "_amazon_item", lambda a: {"title": title})
    monkeypatch.setattr(bjp, "rare_tokens", lambda a: set(rare))
    return bjp._coincidental_match({"asin": "B0TEST", **cand}, url, hits, snip)


def test_compatible_device_page_is_not_this_product(monkeypatch):
    assert _match(monkeypatch, MOUNT, ["EK7000", "AKASO"], ["EK7000"])


def test_single_model_number_is_a_coincidence(monkeypatch):
    title = "クツワ シャボン玉 にじゅうまるのしゃぼんだま PS052"
    assert _match(monkeypatch, title, ["PS052"], ["PS052"])
    assert not _match(monkeypatch, title, ["PS052", "クツワ"], ["PS052"])
    # 語の一覧 (8 語まで) に入らなかった商品名の語が、抜粋か URL にあれば残す
    nerf = "ハズブロ(HASBRO) ナーフ スーパーソーカー G0999"
    assert not _match(monkeypatch, nerf, ["G0999"], ["G0999"], url="https://shop.example/hasbro-nerf-g0999")
    # どの商品名にもある語 (おもちゃ・セット) があるだけでは残さない
    assert _match(monkeypatch, "ナーフ おもちゃ セット F8635", ["F8635"], ["F8635"], snip="おもちゃ セット F8635 便")
    assert not _match(monkeypatch, nerf, ["G0999"], ["G0999"], snip="ナーフの G0999 で遊ぶ")
    assert not _match(monkeypatch, title, ["4901478000000"], ["4901478000000"])  # JAN は 1 つで足りる
    assert _match(monkeypatch, "アーテック 77842 | 077842", ["77842", "077842"], ["77842"])
    # ASIN で紐づいた omcha.jp の実使用記事には求めない
    assert not _match(monkeypatch, title, ["PS052"], [], first_party={"https://a.example/1"})


def test_foreign_page_stays_citable_but_gives_no_long_text(monkeypatch):
    monkeypatch.setattr(bjp, "_trial_book", lambda a: None)
    monkeypatch.setattr(bjp, "rare_tokens", lambda a: {"60447"})
    monkeypatch.setattr(bjp, "_catalog_token_df", lambda: {"60447": 1})
    urls = ["https://a.example/en", "https://b.example/ja"]
    monkeypatch.setattr(bjp, "citable_urls", lambda c, e: urls)
    ex = {u: ("ok", "短い", ["60447", "LEGO"], 200) for u in urls}
    blocks = {urls[0]: sp.text_blocks("<p>The 60447 truck has a roof box and big tires, and the wheels turn well.</p>"),
              urls[1]: sp.text_blocks("<p>60447のトラックは屋根に収納の箱があり、大きなタイヤで走ります。</p>")}
    assert list(bjp._materials({"asin": "B0TEST"}, ex, blocks)) == [urls[1]]


def test_is_japanese():
    assert bjp._is_japanese("G1120 の電池規格は AA 単三 4 本、重量 520g、全長 45cm、対応年齢 8 歳以上です。")
    assert not bjp._is_japanese("The truck has a roof box.") and not bjp._is_japanese("")


def test_page_key():
    assert bjp._page_key("https://a.example/x/") == bjp._page_key("http://a.example/x")
    assert bjp._page_key("https://a.example/x?id=1") != bjp._page_key("https://a.example/x?id=2")
