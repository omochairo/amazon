"""build_post.source_link: 出典のリンクの出し分け (#12830 の水平展開)。

- Amazon・楽天・Yahoo!ショッピング → 紹介リンク (affiliate=True)。楽天・Yahoo の素の URL は包む
- 国内の大きな通販サイト・価格比較サイト (kakaku.com) → None (名前だけ出す)
- それ以外 (メーカー・ニュース・YouTube・専門店・海外の店 等) → 素のリンク (affiliate=False)
"""
import os
import sys
import urllib.parse

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import build_post  # noqa: E402

PARAMS = {"rakutenAffiliateId": "RID", "valuecommerceSid": "SID", "valuecommercePid": "PID"}


@pytest.fixture(autouse=True)
def _params(monkeypatch):
    build_post._source_affiliate_param.cache_clear()
    monkeypatch.setattr(build_post, "_resolve_affiliate_param", lambda secret, name: PARAMS.get(name, ""))
    yield
    build_post._source_affiliate_param.cache_clear()


def test_amazon_is_affiliate_as_is():
    r = build_post.source_link("https://www.amazon.co.jp/dp/B000000000")
    assert r == {"url": "https://www.amazon.co.jp/dp/B000000000", "affiliate": True}


def test_rakuten_item_is_wrapped():
    raw = "https://item.rakuten.co.jp/shop/item1/"
    r = build_post.source_link(raw)
    assert r["affiliate"] is True
    assert r["url"] == "https://hb.afl.rakuten.co.jp/hgc/RID/?pc=" + urllib.parse.quote(raw, safe="")


def test_rakuten_affiliate_url_is_not_double_wrapped():
    raw = "https://hb.afl.rakuten.co.jp/hgc/RID/?pc=https%3A%2F%2Fitem.rakuten.co.jp%2Fa%2F"
    assert build_post.source_link(raw) == {"url": raw, "affiliate": True}


def test_yahoo_store_is_wrapped_with_vc():
    raw = "https://store.shopping.yahoo.co.jp/shop/item.html"
    r = build_post.source_link(raw)
    assert r["affiliate"] is True
    assert r["url"].startswith("https://ck.jp.ap.valuecommerce.com/servlet/referral?sid=SID&pid=PID&vc_url=")
    assert urllib.parse.quote(raw, safe="") in r["url"]


@pytest.mark.parametrize("url", [
    "https://kakaku.com/item/K0000000001/",
    "https://www.yodobashi.com/product/100000001/",
    "https://www.biccamera.com/bc/item/1/",
    "https://www.toysrus.co.jp/s1/",
    "https://dshopping.docomo.ne.jp/products?product_code=x&sku=x",
])
def test_other_shops_and_price_compare_are_unlinked(url):
    assert build_post.source_link(url) is None


@pytest.mark.parametrize("url", [
    "https://www.takaratomy.co.jp/products/x/",
    "https://www.youtube.com/watch?v=abcDEF12345",
    "https://ja.wikipedia.org/wiki/x",
    "https://notkakaku.com/x",
    "https://www.docomo.ne.jp/x",
    # 海外・小さな店は、確かめられるようリンクを残す (K 2026-12-29)
    "https://homy.lt/lv/products/x",
    "https://www.rakufun.com/goods_detail/RAKUTEN/x",
    "https://scubastore.com/kidinn/en/x/1/p",
    "https://japan-figure.com/ja/products/x",
])
def test_others_stay_plain_links(url):
    assert build_post.source_link(url) == {"url": url, "affiliate": False}


def test_missing_affiliate_id_unlinks_rakuten(monkeypatch):
    build_post._source_affiliate_param.cache_clear()
    monkeypatch.setattr(build_post, "_resolve_affiliate_param", lambda secret, name: "")
    assert build_post.source_link("https://item.rakuten.co.jp/shop/item1/") is None


def test_empty():
    assert build_post.source_link("") is None
    assert build_post.source_link(None) is None


def test_valuecommerce_is_not_double_wrapped():
    raw = "https://ck.jp.ap.valuecommerce.com/servlet/referral?sid=1&pid=2&vc_url=x"
    assert build_post.source_link(raw) == {"url": raw, "affiliate": True}


@pytest.mark.parametrize("url", [
    "https://lohaco.yahoo.co.jp/item/1/",
    "https://paypayfleamarket.yahoo.co.jp/item/1",
    "https://auctions.yahoo.co.jp/jp/auction/1",
    "https://paypaymall.yahoo.co.jp/store/x/item/1/",
    "https://amzn.to/abc123",
    "https://amzn.asia/d/abc",
])
def test_other_yahoo_shops_and_short_links_are_unlinked(url):
    assert build_post.source_link(url) is None


def test_yahoo_news_stays_plain():
    url = "https://news.yahoo.co.jp/articles/1"
    assert build_post.source_link(url) == {"url": url, "affiliate": False}


def test_relative_url_stays_plain():
    assert build_post.source_link("/products/x/") == {"url": "/products/x/", "affiliate": False}


def _render_sources(sources, with_global=True, highlights=()):
    import jinja2
    tpl = os.path.join(os.path.dirname(__file__), "..", "templates", "post.md.j2")
    src = open(tpl, encoding="utf-8").read()
    start = src.index("{%- macro affiliate_url(url) -%}")
    end = src.index("{%- endmacro -%}", start) + len("{%- endmacro -%}")
    sec_start = src.index('<ul class="sources-list">')
    sec_end = src.index("</ul>", sec_start) + len("</ul>")
    hl_start = src.index('{%- for h in source_highlights %}')
    hl_end = src.index("endfor %}", hl_start) + len("endfor %}")
    body = src[start:end] + src[sec_start:sec_end] + src[hl_start:hl_end]
    env = jinja2.Environment(autoescape=False)
    if with_global:
        env.globals["source_link"] = build_post.source_link
    return env.from_string(body).render(sources=sources, source_highlights=list(highlights),
                                        amazon_partner_tag="tag-22")


def test_template_renders_affiliate_plain_and_unlinked():
    html = _render_sources([
        {"name": "楽天の店", "url": "https://item.rakuten.co.jp/shop/item1/"},
        {"name": "メーカー", "url": "https://www.takaratomy.co.jp/x/?ref=amazon.co.jp"},
        {"name": "価格.com", "url": "https://kakaku.com/item/K1/"},
    ], highlights=[{"snippet": "s", "url": "https://www.yodobashi.com/p/1/", "host": "yodobashi.com"}])
    assert 'href="https://hb.afl.rakuten.co.jp/hgc/RID/' in html
    assert 'nofollow sponsored" data-cta-slot="source">楽天の店</a>' in html
    # 素のリンクは sponsored・計測の印・Amazon タグを付けない
    assert '<a href="https://www.takaratomy.co.jp/x/?ref=amazon.co.jp" target="_blank" rel="noopener noreferrer nofollow">メーカー</a>' in html
    # 価格比較サイト・紹介料の無い店は名前だけ
    assert "kakaku.com/item" not in html and "<li>価格.com" in html
    assert "yodobashi.com/p/1" not in html and "出典：yodobashi.com</cite>" in html


def test_template_without_global_keeps_old_output():
    html = _render_sources([{"name": "どこか", "url": "https://kakaku.com/item/K1/"}], with_global=False)
    assert '<a href="https://kakaku.com/item/K1/" target="_blank" rel="noopener noreferrer nofollow sponsored" data-cta-slot="source">どこか</a>' in html


def test_hijacked_domain_is_unlinked():
    # muse-inbox#8: ドメインが売却されて賭博サイトになった個人ブログはリンクを外す (名前は残る)
    assert build_post.source_link("https://koha9.com/kumon-ikimonocard/") is None
    assert build_post.source_link("https://www.koha9.com/x") is None
    # muse-inbox#9 / #10: 実在しない出典・タイのサービスに入れ替わったメーカー名のドメイン
    assert build_post.source_link("https://www.example.com/mock1") is None
    assert build_post.source_link("https://news.yahoo.co.jp/articles/dummy") is None
    assert build_post.source_link("https://pompkins.com/") is None
