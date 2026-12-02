"""型違いへの言及が無い記事を書き直しの待ちに積む・書き手に型違いを渡す (navi-brain#211 L3)。

型違いの判定は ``series_siblings.find_siblings`` で、記事ページの早見表 (build_post の
``_recommend_series_siblings``) と同じ条件。ここは data/articles を読んで、

- ``siblings_for(asin)``: 書き手のプロンプトに添える型違い (名前・対象年齢)
- ``rewrite_candidates(...)``: 型違いがあるのに選び方の節 (narrative.how_to_choose) が
  型違いに触れていない記事を、書き直しの待ちに積む順に返す

を作る。積むのは K8 の記事レーン (writer_lane.publish_status) で、余った枠の分だけ。

並び (navi-brain#211 の推奨 3 (c)(d)): 検索の表示回数が多い順 → 型違いが多い順 → 記事が古い順。
ただし表示回数が ``select_rewrite_targets.PROTECT_MIN_IMPRESSIONS`` 以上の商品ページは
自動の書き直しから外す (#165 T16 と同じ。書き直しは本文を丸ごと作り直すので、
表示のあるページほど失うものが大きい)。
"""
from __future__ import annotations

import json
import os
import re
from typing import Any, Iterable

import series_siblings

_BODY_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})-(B0[A-Z0-9]{8})\.json$")

_CACHE: dict[str, tuple[tuple, dict[str, dict[str, Any]], dict[str, list[str]]]] = {}


def _brand(raw: Any) -> str | None:
    if not raw:
        return None
    from brand_normalizer import normalize as normalize_brand
    nb = normalize_brand(raw)
    if nb is None or nb.exclude_from_taxonomy:
        return None
    return nb.canonical


def _how_to_choose_text(data: dict) -> str:
    narr = data.get("narrative")
    v = narr.get("how_to_choose") if isinstance(narr, dict) else None
    if isinstance(v, list):
        return "\n".join(x for x in v if isinstance(x, str))
    return v if isinstance(v, str) else ""


def load_articles(articles_dir: str = "data/articles") -> dict[str, dict[str, Any]]:
    """ASIN ごとに最新の本文 1 本: ``{asin: {slug, date, name, brand, target_age, how_to_choose}}``。"""
    newest: dict[str, tuple[str, str]] = {}
    try:
        names = os.listdir(articles_dir)
    except OSError:
        return {}
    for fn in names:
        m = _BODY_RE.match(fn)
        if not m:
            continue
        date, asin = m.group(1), m.group(2)
        if asin not in newest or date > newest[asin][0]:
            newest[asin] = (date, fn)
    out: dict[str, dict[str, Any]] = {}
    for asin, (date, fn) in newest.items():
        try:
            with open(os.path.join(articles_dir, fn), encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(data, dict):
            continue
        product = data.get("product") if isinstance(data.get("product"), dict) else {}
        out[asin] = {
            "slug": fn[:-5],
            "date": date,
            "name": str(product.get("name") or ""),
            "brand": _brand(product.get("brand")),
            "target_age": str(product.get("target_age") or ""),
            "how_to_choose": _how_to_choose_text(data),
        }
    return out


def siblings_map(articles: dict[str, dict[str, Any]]) -> dict[str, list[str]]:
    """``{asin: [型違いの asin, ...]}`` (型違いがある記事だけ)。build_post の早見表と同じ判定。"""
    from brand_normalizer import name_variants
    from candidate_priority import load_character_terms, match_character

    terms = load_character_terms()

    def character_of(n: str) -> str | None:
        return match_character({"title": n}, terms)

    cands = [(a, v["name"], v["brand"]) for a, v in articles.items()]
    by_brand: dict[str, list[tuple[str, str, str | None]]] = {}
    for c in cands:
        if c[2]:
            by_brand.setdefault(c[2], []).append(c)
    out: dict[str, list[str]] = {}
    for a, v in articles.items():
        b = v["brand"]
        if not b:
            continue
        found = series_siblings.find_siblings(
            a, v["name"], b, by_brand.get(b, ()),
            character_of=character_of, brand_words=name_variants(b),
        )
        if found:
            out[a] = [s for _j, s in found]
    return out


def _signature(articles_dir: str) -> tuple:
    """本文のファイル名・更新時刻・大きさ。記事レーンは途中で作業ツリーを origin/main に
    切り替えるので (fresh_branch)、場所だけをキーにすると古い記事一覧を返す。"""
    try:
        return tuple(sorted((e.name, e.stat().st_mtime_ns, e.stat().st_size)
                            for e in os.scandir(articles_dir) if _BODY_RE.match(e.name)))
    except OSError:
        return ()


def _load(articles_dir: str) -> tuple[dict[str, dict[str, Any]], dict[str, list[str]]]:
    key = os.path.abspath(articles_dir)
    sig = _signature(articles_dir)
    hit = _CACHE.get(key)
    if hit is None or hit[0] != sig:
        arts = load_articles(articles_dir)
        hit = (sig, arts, siblings_map(arts))
        _CACHE[key] = hit
    return hit[1], hit[2]


def _comparable(asin: str, articles: dict[str, dict[str, Any]],
                sib: dict[str, list[str]]) -> list[str]:
    """書き手に書き分けさせる型違い。早見表の型違いから、名前が自分の名前を丸ごと含むものを除く。

    「TREEスロープ」と「エデュテ TREEスロープ」、「ハリネズミ」と「ハリネズミ ピンク」のように、
    同じ商品の別出品や色違いが混ざる (2026-12-02 の実データで書き直し候補 358 本のうち 66 本)。
    「Tamagotchi Pop!」と「Vol.2」のような本当の型違いも落ちるが、書き直しは本文を作り直すので
    取り違えの方が高くつく。早見表 (build_post) には出る。
    """
    from brand_normalizer import name_variants

    own = articles[asin]
    strip = [own["brand"], *name_variants(own["brand"])] if own["brand"] else []
    core = series_siblings.normalize_name(own["name"], strip)
    return [s for s in sib.get(asin, []) if s in articles
            and core not in series_siblings.normalize_name(articles[s]["name"], strip)]


def siblings_for(asin: str, articles_dir: str = "data/articles") -> list[dict[str, str]]:
    """書き手に渡す型違い: ``[{name, target_age}]`` (似ている順)。ASIN は渡さない (本文に出させない)。"""
    arts, sib = _load(articles_dir)
    if asin not in arts:
        return []
    return [{"name": arts[s]["name"], "target_age": arts[s]["target_age"]}
            for s in _comparable(asin, arts, sib)]


def mentions_any_sibling(asin: str, articles: dict[str, dict[str, Any]],
                         sib: dict[str, list[str]]) -> bool:
    own = articles[asin]
    return any(series_siblings.mentions_sibling(own["how_to_choose"], own["name"], articles[s]["name"])
               for s in sib.get(asin, []) if s in articles)


def rewrite_candidates(
    articles_dir: str = "data/articles",
    impressions: dict[str, int] | None = None,
    exclude: Iterable[str] = (),
    protect_min: int | None = None,
) -> list[str]:
    """型違いがあり、選び方の節が型違いに触れていない記事を、積む順に返す。

    ``impressions`` は商品ページの直近の表示回数 (select_rewrite_targets.page_impressions)。
    ``protect_min`` 以上の記事は外す (既定は select_rewrite_targets.PROTECT_MIN_IMPRESSIONS)。
    """
    if protect_min is None:
        from select_rewrite_targets import PROTECT_MIN_IMPRESSIONS
        protect_min = PROTECT_MIN_IMPRESSIONS
    if impressions is None:  # 渡されなければ読む (守る規則を黙って外さない)
        from select_rewrite_targets import page_impressions
        impressions = page_impressions()
    imp = impressions
    skip = set(exclude)
    arts, sib = _load(articles_dir)
    rows = []
    for asin in sib:
        if asin in skip or asin not in arts:
            continue
        if imp.get(asin, 0) >= protect_min:
            continue
        if mentions_any_sibling(asin, arts, sib):
            continue
        comparable = _comparable(asin, arts, sib)
        if len(comparable) != len(sib[asin]):
            continue  # 同じ商品の別出品かもしれない型違いがある記事は積まない
        rows.append((-imp.get(asin, 0), -len(comparable), arts[asin]["date"], asin))
    rows.sort()
    return [r[3] for r in rows]


def prompt_note(asin: str, articles_dir: str = "data/articles") -> str:
    """書き手のプロンプトに添える段落。型違いが無ければ空文字。"""
    sibs = siblings_for(asin, articles_dir)
    if not sibs:
        return ""
    lines = []
    for s in sibs:
        age = f"（対象年齢: {s['target_age']}）" if s["target_age"] else ""
        lines.append(f"- {s['name']}{age}")
    return (
        "【同じシリーズの型違い (narrative.how_to_choose に必ず書く)】\n"
        "本サイトには、この商品と同じシリーズの次の商品のレビューもあります。記事ページでは"
        "型違いの年齢・価格・知育スコアの表がシステム側で自動表示されます。\n"
        + "\n".join(lines) + "\n"
        "- narrative.how_to_choose では、この商品と上の型違いを商品名で挙げ、"
        "「どんな子・家庭にはどの型が合うか」を、対象年齢と商品名から分かる違い (ピース数・サイズ・"
        "セット内容・キャラクターなど) で書き分けてください。\n"
        "- 型違いについて書いてよいのは、上の商品名と対象年齢から分かることだけです。型違いの機能・"
        "遊び方・評判を推測で書かないでください。価格・ASIN コードも書かないでください "
        "(価格は表が最新の値を出します)。\n"
        "- 商品名と対象年齢から違いが読み取れないときは、書き分けを作らず「同じシリーズに〇〇もある」"
        "と触れるだけにしてください (推測で書かないことが優先です)。\n"
        "- 上の型違いは、competitors.json に無くても商品名で挙げて構いません (本サイトで公開中の商品です)。"
        "テンプレート §5.F・§8 の「同梱データ内の商品だけに言及する」「competitors が空なら固有の商品名を"
        "出さない」の例外として扱ってください (competitors.json の商品の扱いは変わりません)。"
    )
