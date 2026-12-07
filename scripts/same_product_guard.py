"""同じ商品の別出品を、記事レーンの候補選びの前に外す (navi-brain#211 R0)。

なぜ: 記事レーンの候補選び (article_pick) は、既にある記事と同じ ASIN しか外していない。
同じ商品が別の ASIN (出品者違い・再出品) で候補に来ると、もう 1 本の記事になり、
同じ検索語に 2 ページが並んで食い合う (たまごっちパラダイス・ボルメテウスの書は
後から転送と blocklist で片づけた)。

判定 (どちらか一方で同じ商品とみなす。わざと厳しくしている):
- JAN が同じ
- Amazon の商品名を ``series_siblings.normalize_name`` で正規化して、完全に同じ (8 文字以上)

部分一致はしない。「シャインアルカナロッド」と「ミニチュアコレクション シャインアルカナロッド」、
「ジェリーブロックス ベーシック 20 ピース」と「のりものセット 35 ピース」は別の商品 (型違い) で、
型違いは記事を分けて、選び方の節の早見表 (L3) でつなぐ。

商品名と JAN は ``data/raw/per_asin/<ASIN>/amazon.json`` の item から読む。無ければ記事の
product.name_full (商品名だけ) を使う。読めないものは判定しない (pick を止めない)。
"""
from __future__ import annotations

import glob
import json
import os
import re
from typing import Callable, Iterable, Mapping

from series_siblings import normalize_name

MIN_NAME_LEN = 8
# 記事の本文だけ (.seo.json / .quality.json などの補助ファイルは数えない)
_ARTICLE_FILE = re.compile(r"^\d{4}-\d{2}-\d{2}-(B0[0-9A-Z]{8})\.json$")


def _clean_jan(v) -> str | None:
    s = re.sub(r"\D", "", str(v or ""))
    # 8/13 桁は JAN、12 桁は輸入品の UPC (fetch_amazon.extract_jan が jan_code に入れる)
    return s if len(s) in (8, 12, 13) else None


def _name_key(title: str | None) -> str | None:
    k = normalize_name(title or "")
    return k if len(k) >= MIN_NAME_LEN else None


def read_item(asin: str, per_asin_dir: str = "data/raw/per_asin") -> dict:
    """per_asin の Amazon の item (無い・壊れていれば空)。"""
    try:
        with open(os.path.join(per_asin_dir, asin, "amazon.json"), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    item = data.get("item") if isinstance(data, dict) else None
    return item if isinstance(item, dict) else {}


def keys_of(item: Mapping | None, fallback_title: str | None = None) -> tuple[str | None, str | None]:
    """``(JAN, 正規化した商品名)``。どちらも無ければ None。"""
    item = item or {}
    return _clean_jan(item.get("jan_code")), _name_key(item.get("title") or fallback_title)


def build_index(articles_dir: str = "data/articles",
                per_asin_dir: str = "data/raw/per_asin") -> dict[str, dict[str, set[str]]]:
    """既にある記事の ``{"jan": {JAN: {ASIN}}, "name": {名前: {ASIN}}}``。"""
    idx: dict[str, dict[str, set[str]]] = {"jan": {}, "name": {}}
    seen: set[str] = set()
    for path in sorted(glob.glob(os.path.join(articles_dir, "*.json")), reverse=True):
        m = _ARTICLE_FILE.match(os.path.basename(path))
        if not m or m.group(1) in seen:  # 書き直しで新旧 2 本あるときは新しい方だけ
            continue
        asin = m.group(1)
        seen.add(asin)
        fallback = None
        item = read_item(asin, per_asin_dir)
        if not item.get("title"):
            try:
                with open(path, encoding="utf-8") as f:
                    fallback = ((json.load(f) or {}).get("product") or {}).get("name_full")
            except (OSError, ValueError, AttributeError):
                fallback = None
        jan, name = keys_of(item, fallback)
        if jan:
            idx["jan"].setdefault(jan, set()).add(asin)
        if name:
            idx["name"].setdefault(name, set()).add(asin)
    return idx


def make_checker(index: Mapping[str, Mapping[str, set[str]]],
                 items: Iterable[Mapping] = (),
                 per_asin_dir: str = "data/raw/per_asin",
                 read: Callable[[str], dict] | None = None) -> Callable[[str], str | None]:
    """ASIN -> 同じ商品の既存記事の ASIN (無ければ None) を返す関数。

    ``items`` は amazon.json の items[] (JAN と商品名を先にここから取る。無い ASIN は per_asin)。
    自分自身の記事は数えない (書き直しの候補を自分と一致させない)。

    返す関数には ``.claim(asin)`` が付いている。候補として選んだ ASIN を claim すると、
    同じ回の後の判定で、その商品の別出品も外す (まだ記事になっていない同じ商品が同じ日の
    候補に 2 件並んだとき)。
    """
    by_asin = {i.get("asin"): i for i in items if isinstance(i, dict) and i.get("asin")}
    reader = read or (lambda a: read_item(a, per_asin_dir))
    keys_cache: dict[str, tuple[str | None, str | None]] = {}
    claimed: dict[str, dict[str, str]] = {"jan": {}, "name": {}}

    def _keys(asin: str) -> tuple[str | None, str | None]:
        if asin not in keys_cache:
            try:
                item = dict(reader(asin) or {})
                own = by_asin.get(asin) or {}
                for k in ("jan_code", "title"):  # amazon.json の今日の値を優先する
                    if own.get(k):
                        item[k] = own[k]
                keys_cache[asin] = keys_of(item)
            except Exception:  # 判定の失敗で pick を止めない (fail-open)
                keys_cache[asin] = (None, None)
        return keys_cache[asin]

    def check(asin: str) -> str | None:
        jan, name = _keys(asin)  # 読み込みは 1 ASIN 1 回 (索引の引き当ては毎回でも軽い)
        for kind, key in (("jan", jan), ("name", name)):
            if not key:
                continue
            others = sorted(set(index.get(kind, {}).get(key, ())) - {asin})
            if others:
                return others[0]
            other = claimed[kind].get(key)
            if other and other != asin:
                return other
        return None

    def claim(asin: str) -> None:
        jan, name = _keys(asin)
        for kind, key in (("jan", jan), ("name", name)):
            if key:
                claimed[kind].setdefault(key, asin)

    check.claim = claim  # type: ignore[attr-defined]
    return check
