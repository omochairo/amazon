"""sitemap_pages.py — 本番の sitemap に載っている URL（= Google に index させたいページ）の一覧。

検索データの所見（A-1 低クリック率・A-2 あと少しで 1 ページ目・A-3 奪い合い）は、
GSC に表示が残っている URL をそのまま挙げる。noindex にしたタグ・転送済みのページ・
canonical で別ページへ寄せたページも、Google の表示がしばらく残るので毎週挙がる
（navi-brain#276 の 20 件のうち 5 件がこれ）。直す対象が無いので数えたくない。

noindex の条件は Hugo のテンプレート（head.html・is_noindex_term.html ほか）に散っていて、
Python で同じ条件を作り直すと食い違う。sitemap.xml は同じ条件を写して noindex のページを
落としている（hugo/layouts/_default/sitemap.xml）ので、本番の sitemap を 1 回読み、
**載っていない URL を所見から外す**。

取れなかったとき・件数が少なすぎるとき（配信の事故で空に近い sitemap）は None を返し、
呼ぶ側は何も外さない（全部を外して所見が 0 件になるのを防ぐ）。
"""
from __future__ import annotations

import logging
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

logger = logging.getLogger(__name__)

SITEMAP_URL = "https://navi.omcha.jp/sitemap.xml"
# 2026-12 の本番は約 4,100 URL。これを大きく下回るのは配信の事故とみて使わない
MIN_URLS = 1000
MAX_FILES = 20
TIMEOUT = 30


def _tag(t: str) -> str:
    return t.split("}")[-1]


def parse(xml_text: str) -> tuple[str, list[str]]:
    """(urlset / sitemapindex / unknown, loc の一覧)。"""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return "unknown", []
    locs = [g.text.strip() for c in root for g in c if _tag(g.tag) == "loc" and g.text]
    return _tag(root.tag), locs


FILE_EXTS = (".xml", ".html", ".json", ".txt", ".webmanifest")


def path_of(url: str) -> str:
    """URL のパス。%エンコード・大文字小文字・末尾 / をそろえ、クエリ・断片は落とす。

    GSC と sitemap で同じページの書き方が違っても一致させる（違えば載っているページを誤って外す）。
    """
    p = urllib.parse.unquote(urllib.parse.urlsplit(str(url)).path or "/").lower()
    if not p.endswith("/") and not p.endswith(FILE_EXTS):
        p += "/"
    return p


def _fetch(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "navi-analytics/1.0"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:  # noqa: S310 (固定の自サイト)
        return r.read().decode("utf-8", errors="replace")


def load(url: str = SITEMAP_URL, fetch=_fetch, min_urls: int = MIN_URLS) -> frozenset[str] | None:
    """sitemap（sitemapindex なら子も）に載っているパスの集合。取れなければ None。"""
    todo, seen, paths = [url], set(), set()
    while todo:
        if len(seen) >= MAX_FILES:
            logger.warning("sitemap のファイルが %d を超えた。一覧が欠けるので外さずに進める", MAX_FILES)
            return None
        u = todo.pop(0)
        if u in seen:
            continue
        seen.add(u)
        try:
            kind, locs = parse(fetch(u))
        except Exception as e:  # noqa: BLE001 — 取れなければ外さないだけ
            logger.warning("sitemap を読めなかった（%s）: %s", u, e)
            return None
        if kind == "sitemapindex":
            todo += locs
        elif kind == "urlset":
            paths.update(path_of(x) for x in locs)
        else:
            logger.warning("sitemap の形が分からない: %s", u)
            return None
    if len(paths) < min_urls:
        logger.warning("sitemap の URL が %d 件しかない（下限 %d）。外さずに進める", len(paths), min_urls)
        return None
    logger.info("sitemap: %d URL", len(paths))
    return frozenset(paths)


def is_unlisted(url: str, listed: frozenset[str] | None) -> bool:
    """sitemap に載っていない（noindex・転送・別ページへ寄せた）URL か。一覧が無ければ False。"""
    return listed is not None and path_of(url) not in listed
