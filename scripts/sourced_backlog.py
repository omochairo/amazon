#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""事前収集の出典がすでに揃っている未記事の商品を、記事レーンの候補の後ろに足す (navi-brain#170 D1)。

記事レーン (writer_lane.py) の候補は amazon.json (約 80 件) と各プール (約 50 件) から
選ばれる。ところが per_asin には、事前収集 (34-third-party-sources) で別サイトの出典が
2 つ以上集まっているのに一度も候補に上がらない未記事の商品が 1,200 件ほど残っていた
(2026-12-03 実測)。無作為の 50 件に事前チェックを当てると 10 件が通った (20%。
同じ時期のレーンの候補の通過率は 15.5%)。

ここで選ぶのは候補だけ。出典の中身は今までどおり writer_lane の事前チェック
(本文を開いて商品を特定できるか) が判定し、落ちた商品は source_status に記録されて
次からは出ない (二度と枠を使わない)。LLM も Tavily も使わない。

足すのは新しい商品 (source_rules.is_new_product) と、まとめの予定表に当たる商品だけ (navi-brain#301・
K 2026-12-30)。古い商品は公開しても検索のクリックがほとんど無いので、枠が余っても足さない。
どれを足してよいか・先に回すかは呼び出し側が ``wanted`` で渡す (無ければ全部)。

並びは、まだ一度も記事レーンが見ていない商品 (出典の状態にも台帳にも無い) を先に、その中は
題と要約に商品の名前が出る第三者候補のサイトが多い順 (named_sites)、同じなら
5,000 円以上で格付けのあるメーカーの商品が先 (navi-brain#301・K 2027-01-02)、それも同じなら per_asin の商品データの新しい順 (古い価格の商品を先に書かないため)。商品データが新しい
商品ほど通常の候補で試し済みのことが多く、新しい順だけだと試し済みが先頭を占める
(2026-12-03 の実データで上位 30 件中 6 件)。
"""
from __future__ import annotations

import json
import os

POOL = "sourced-backlog"
MIN_SITES = 2
# build_jules_prompt.source_candidates が書き手に渡す第三者候補の上限と同じ
MAX_THIRD = 8


def _jload(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _third_party(per_dir, asin):
    """事前収集の第三者候補 (source_candidates と同じ選び方の先頭 8 件) のサイトの集合。

    戻り値は [(サイト, source)]。サイトは quality_gate と同じ source_sites.site_key
    (SNS は全部で 1 サイト)。
    """
    import score_per_asin_info as sc
    import source_sites
    from urllib.parse import urlparse
    try:
        data = _jload(os.path.join(per_dir, asin, "third_party_sources.json"))
    except (OSError, ValueError):
        return []
    urls = []
    for src in (data.get("sources") or []) if isinstance(data, dict) else []:
        url = src.get("url") if isinstance(src, dict) else None
        if not isinstance(url, str) or not url or sc.link_dead(src) or sc.is_search_result_url(url):
            continue
        host = src.get("host") if isinstance(src.get("host"), str) else ""
        try:
            if sc.host_kind(host or urlparse(url).netloc, url) != "third_party":
                continue
        except ValueError:  # 壊れた URL (不正な IPv6 など) は数えない
            continue
        urls.append((url, src))
    out = []
    for url, src in urls[:MAX_THIRD]:
        host = source_sites.host_of(url)
        if not host or source_sites.is_retail(host):
            continue
        if source_sites.registered_domain(host).split(".")[0] == "amazon":  # citable_urls と同じ
            continue
        out.append((source_sites.site_key(host), src))
    return out


def third_party_sites(per_dir, asin):
    """事前収集の第三者候補のサイトの集合。"""
    return {site for site, _ in _third_party(per_dir, asin)}


def named_sites(per_dir, asin):
    """事前収集の題・要約に商品の名前が出る第三者候補のサイト数 (MIN_SITES で打ち切り)。並びにだけ使う。

    判定の語は記事レーンの事前チェック (build_jules_prompt.citable_urls) と同じ。違うのは、
    ページを開かず Tavily の題と要約を見ること。過去の事前チェックの結果 787 件に当てると
    (2026-12-23)、通った割合は 2 サイト 76%・1 サイト 34%・0 サイト 8% だった。
    0 でも通る商品があるので、外すのには使わない。
    """
    import build_jules_prompt as bjp
    import source_pages
    d = _jload(os.path.join(per_dir, asin, "amazon.json"))
    item = d.get("item") or {}
    tokens = source_pages.identity_tokens(item.get("title") or "", (item.get("jan_code") or "",))
    rare = bjp.rare_tokens(asin)
    sites = set()
    for site, src in _third_party(per_dir, asin):
        text = f"{src.get('title') or ''} {src.get('snippet') or ''}"
        hits = [t for t in tokens if t in text]
        if (source_pages.strong_match(hits) and bjp.identifies_product(hits)
                and any(h in rare for h in hits)):
            sites.add(site)
    return min(len(sites), MIN_SITES)


def _fetched_at(per_dir, asin):
    """書いてよい商品データなら取得日時、だめなら None。

    通常の候補 (amazon.json) が取得時に外す商品を同じ判定で外す: 出品終了 (status gone)・
    題名なし・信頼できない出品者・「残り N 点」の転売の兆候 (fetch_amazon)。per_asin には
    これらも書き出されている (2026-12-03 の実データで候補 1,234 件中 約 260 件)。
    """
    import fetch_amazon
    try:
        d = _jload(os.path.join(per_dir, asin, "amazon.json"))
    except (OSError, ValueError):
        return None
    if not isinstance(d, dict) or d.get("status") == "gone":
        return None
    item = d.get("item") if isinstance(d.get("item"), dict) else {}
    if not item.get("title"):
        return None
    if not fetch_amazon.is_trusted_seller(str(item.get("seller") or "")):
        return None
    if fetch_amazon.is_low_stock_reseller_signal(str(item.get("availability") or "")):
        return None
    ts = d.get("fetched_at") or item.get("fetched_at")
    return ts if isinstance(ts, str) else None


def min_sites(asin) -> int:
    """事前収集のサイトがいくつあれば候補にするか。書くのに要る数 (新発売は 1) と同じ。"""
    from source_rules import required_non_sales_sites
    return min(MIN_SITES, required_non_sales_sites(asin))


def candidates(exclude, cap, per_dir="data/raw/per_asin", blocked=(), genre_flagged=None,
               scorer=None, checked=(), same_product=None, prefer=(), named=None, ready=(),
               wanted=None):
    """候補の ASIN を最大 cap 件返す (並びはモジュールの説明)。

    prefer: 先に回す ASIN (まとめの予定表に当たる商品。navi-brain#218 C4)。まだ見ていない商品より前。
        dict (ASIN -> 順位) なら順位の小さいほうが先 (まだ見ていない商品が先、の次に効く)。

    exclude: 外す ASIN (既存記事・open PR・ロック・出典の状態が待ち・直近の不合格・今回の候補)。
    blocked: blocklist / quarantine。genre_flagged: ASIN -> ジャンル不一致か。
    scorer: score_per_asin_info (should_defer で素材の足りない商品を外す。None なら外さない)。
    checked: 記事レーンが見たことのある ASIN (後ろに回す。外しはしない)。
    ready: 記事レーンが別の検索で出典を見つけ、事前チェックを通した ASIN (extra_source_search)。
        事前収集のサイト数と採点は見ずに、先頭に置く。
    wanted: ASIN -> 先に回す点 (大きいほど先)。None を返した商品は足さない (navi-brain#301)。
        ready の次、prefer より前に効く。
    named: (per_dir, asin) -> 並びの点 (named_sites)。None か失敗した商品は 0。
    same_product: ASIN -> 同じ商品の既存記事 (か今回の候補) の ASIN か None
    (navi-brain#211 R0。``same_product_guard.make_checker``。``.claim`` があれば足した候補を渡す)。
    商品データ (per_asin/<ASIN>/amazon.json) の無い商品は書けないので外す。
    """
    if cap <= 0:
        return []
    import candidate_priority
    try:
        names = os.listdir(per_dir)
    except OSError:
        return []
    exclude = set(exclude)
    blocked = set(blocked)
    checked = set(checked)
    ready = set(ready)
    prefer = dict(prefer) if isinstance(prefer, dict) else dict.fromkeys(prefer, 0)
    found = []
    for asin in names:
        if asin in exclude or asin in blocked:
            continue
        want = wanted(asin) if wanted is not None else 0
        if want is None:
            continue
        try:
            if asin not in ready and len(third_party_sites(per_dir, asin)) < min_sites(asin):
                continue
            ts = _fetched_at(per_dir, asin)
        except Exception:  # noqa: BLE001,S112 — 1 商品のデータが壊れていても他は見る
            continue
        if ts is None:
            continue
        score = 0
        if named is not None:
            try:
                score = named(per_dir, asin)
            except Exception:  # noqa: BLE001,S112 — 点が付けられなくても候補には残す
                pass
        found.append((asin in ready, want, asin in prefer, asin not in checked, -prefer.get(asin, 0), score,
                      candidate_priority.price_first(asin, per_dir), ts, asin))
    found.sort(reverse=True)
    out = []
    for *_, asin in found:
        if len(out) >= cap:
            break
        try:
            if genre_flagged is not None and genre_flagged(asin):
                continue
        except Exception:  # noqa: BLE001,S112 — 判定の失敗で止めない (article_pick と同じ fail-open)
            pass
        if scorer is not None and asin not in ready:
            try:
                if scorer.should_defer(scorer.score_asin(asin)):
                    continue
            except Exception:  # noqa: BLE001,S112 — 採点できない商品は足さない
                continue
        if same_product is not None:
            try:
                if same_product(asin):
                    continue
                claim = getattr(same_product, "claim", None)
                if claim is not None:
                    claim(asin)
            except Exception:  # noqa: BLE001,S112 — 判定の失敗で止めない (fail-open)
                pass
        out.append(asin)
    return out
