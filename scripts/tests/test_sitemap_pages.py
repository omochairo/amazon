"""sitemap_pages.py のテスト。ネットワークに出ない（fetch を差し替える）。"""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import sitemap_pages as S  # noqa: E402

NS = 'xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"'


def _urlset(paths):
    return f"<urlset {NS}>" + "".join(f"<url><loc>https://navi.omcha.jp{p}</loc></url>" for p in paths) + "</urlset>"


def test_path_of_normalizes():
    assert S.path_of("https://navi.omcha.jp/products/b0x/") == "/products/b0x/"
    assert S.path_of("https://navi.omcha.jp/products/b0x") == "/products/b0x/"
    assert S.path_of("https://navi.omcha.jp/products/b0x/?a=1#f") == "/products/b0x/"
    assert S.path_of("https://navi.omcha.jp") == "/"
    assert S.path_of("https://navi.omcha.jp/index.xml") == "/index.xml"
    assert S.path_of("https://navi.omcha.jp/tags/%E3%81%82/") == S.path_of("https://navi.omcha.jp/tags/あ/")
    assert S.path_of("https://navi.omcha.jp/Products/B0X/") == "/products/b0x/"
    assert S.path_of("https://navi.omcha.jp/posts/v1.2") == "/posts/v1.2/"   # ドットを含むスラッグ


def test_load_urlset_and_index():
    pages = {"https://s/sitemap.xml": f'<sitemapindex {NS}><sitemap><loc>https://s/a.xml</loc></sitemap>'
                                      f'<sitemap><loc>https://s/b.xml</loc></sitemap></sitemapindex>',
             "https://s/a.xml": _urlset(["/", "/products/a/"]),
             "https://s/b.xml": _urlset(["/tags/t/"])}
    got = S.load("https://s/sitemap.xml", fetch=pages.__getitem__, min_urls=1)
    assert got == frozenset({"/", "/products/a/", "/tags/t/"})


def test_load_gives_none_when_unusable():
    def boom(_u):
        raise OSError("down")
    assert S.load("u", fetch=boom, min_urls=1) is None
    assert S.load("u", fetch=lambda _u: "<html>not xml", min_urls=1) is None
    assert S.load("u", fetch=lambda _u: _urlset(["/a/"]), min_urls=2) is None   # 少なすぎる sitemap は使わない
    many = f'<sitemapindex {NS}>' + "".join(f"<sitemap><loc>https://s/{i}.xml</loc></sitemap>"
                                            for i in range(S.MAX_FILES + 1)) + "</sitemapindex>"
    def fetch(u):
        return many if u == "root" else _urlset([f"/{u}/"])
    assert S.load("root", fetch=fetch, min_urls=1) is None   # 一覧が欠けるなら外さない


def test_is_unlisted():
    listed = frozenset({"/products/a/"})
    assert S.is_unlisted("https://navi.omcha.jp/tags/x/", listed) is True
    assert S.is_unlisted("https://navi.omcha.jp/products/a", listed) is False
    assert S.is_unlisted("https://navi.omcha.jp/tags/x/", None) is False
