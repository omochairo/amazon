#!/usr/bin/env python3
"""商品記事を「型」ごとに分けて、検索から購入リンクのクリックまでを並べる (navi-brain#165 T7)。

型: キャラクター玩具か / 新発売か (ASIN 先頭) / ブランドの区分 (tier) / 今の価格帯 / 今の在庫。
並べる数: 記事数・検索の表示とクリック (GSC)・page_view と購入リンクのクリック (GA4)。

T16 で記事にする商品を新発売・キャラクターに寄せた結果、購入リンクのクリックまで届いているかを
確かめるためのもの。format_affiliate_click_report.py の表 (j) として週次で navi-brain#169 に出る。
**数字は private の issue にだけ出す。public のログ・job summary には出さない。**

記事の属性は「今」の状態 (最新の記事ファイル・価格の最新の観測) で決める。期間中に価格や在庫が
変わった商品も、今の区分にまとめて数える。
"""
from __future__ import annotations

import json
import pathlib
import re
import sys
from collections import defaultdict
from datetime import date
from typing import Any, Callable, Iterable

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

_ARTICLE_RE = re.compile(r"^/products/([a-z0-9]{10})/", re.IGNORECASE)
_GSC_PAGE_RE = re.compile(r"/products/([a-z0-9]{10})/", re.IGNORECASE)
_FILE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})-([A-Z0-9]{10})\.json$")

# 価格帯 (円・今の Amazon 価格)。上限を含まない
PRICE_BANDS: tuple[tuple[str, int, int], ...] = (
    ("〜3,000円", 1, 3000),
    ("3,000〜5,000円", 3000, 5000),
    ("5,000〜10,000円", 5000, 10000),
    ("10,000円〜", 10000, 10**9),
)
NO_PRICE = "価格なし"

STOCK_LABELS = {
    "instock": "在庫あり",
    "low_stock": "残りわずか",
    "outofstock": "在庫切れ・取扱いなし",
    "preorder": "予約",
    "unknown": "不明",
}

DIMENSIONS: tuple[tuple[str, str], ...] = (
    ("new_character", "新発売 × キャラクター玩具 (T16 で寄せた型)"),
    ("character", "キャラクター玩具"),
    ("new", "新発売 (ASIN が B0G 以上)"),
    ("tier", "ブランドの区分"),
    ("band", "今の価格帯"),
    ("stock", "今の在庫"),
)


def price_band(price: Any) -> str:
    try:
        p = int(price)
    except (TypeError, ValueError):
        return NO_PRICE
    for label, lo, hi in PRICE_BANDS:
        if lo <= p < hi:
            return label
    return NO_PRICE


def latest_amazon_observation(path: pathlib.Path) -> dict:
    """data/price_history/<ASIN>.jsonl の最後の Amazon の観測。無ければ {}。"""
    last: dict = {}
    try:
        with path.open(encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    r = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(r, dict) and r.get("source", "amazon") == "amazon":
                    last = r
    except OSError:
        return {}
    return last


def _latest_article_files(articles: pathlib.Path) -> dict[str, pathlib.Path]:
    best: dict[str, pathlib.Path] = {}
    if not articles.is_dir():
        return best
    for p in articles.glob("*.json"):
        m = _FILE_RE.match(p.name)
        if not m:
            continue
        asin = m.group(2)
        if asin not in best or p.name > best[asin].name:
            best[asin] = p
    return best


def load_article_attrs(repo_root: pathlib.Path, asins: Iterable[str] | None = None,
                       *, character_terms=None, tier_of: Callable[[str], str] | None = None,
                       stock_of: Callable[[Any], str] | None = None) -> dict[str, dict[str, str]]:
    """ASIN → {character, new, tier, band, stock}。記事ファイルがある ASIN だけ。

    asins を渡すとその分だけ読む (表に出る ASIN だけ読めば足りる)。
    """
    import source_rules
    if character_terms is None:
        import candidate_priority
        character_terms = candidate_priority.load_character_terms(
            repo_root / "data" / "character_terms.yaml")
    if tier_of is None:
        import candidate_priority
        tier_of = candidate_priority.brand_tier
    if stock_of is None:
        import buy_offer_rules
        stock_of = buy_offer_rules.amazon_stock_state
    import candidate_priority

    files = _latest_article_files(repo_root / "data" / "articles")
    wanted = set(files) if asins is None else {a.upper() for a in asins} & set(files)
    out: dict[str, dict[str, str]] = {}
    for asin in sorted(wanted):
        try:
            doc = json.loads(files[asin].read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        product = doc.get("product") or {}
        name = str(product.get("name_full") or product.get("name") or doc.get("title") or "")
        brand = str(product.get("brand") or "")
        obs = latest_amazon_observation(repo_root / "data" / "price_history" / f"{asin}.jsonl")
        char = candidate_priority.match_character({"title": name, "brand": brand}, character_terms)
        is_new = source_rules.is_new_product(asin)
        out[asin] = {
            "new_character": f"{'新発売' if is_new else '既存'} × {'キャラクター' if char else 'それ以外'}",
            "character": "キャラクター" if char else "それ以外",
            "new": "新発売" if is_new else "それ以外",
            "tier": f"tier {tier_of(brand) or 'D'}" if brand else "ブランド不明",
            "band": price_band(obs.get("price")),
            "stock": STOCK_LABELS.get(stock_of(obs.get("availability")), "不明") if obs else "不明",
        }
    return out


def _in(d: Any, start: date, end: date) -> bool:
    try:
        x = date.fromisoformat(str(d)[:10])
    except ValueError:
        return False
    return start <= x <= end


def gsc_by_asin(path: pathlib.Path, start: date, end: date) -> dict[str, tuple[int, int]]:
    """gsc_by_page.jsonl の商品ページを ASIN ごとに (表示, クリック) で合計する。"""
    agg: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    try:
        with path.open(encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    r = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(r, dict) or not _in(r.get("date"), start, end):
                    continue
                m = _GSC_PAGE_RE.search(str(r.get("page") or ""))
                if not m:
                    continue
                try:
                    agg[m.group(1).upper()][0] += int(r.get("impressions") or 0)
                    agg[m.group(1).upper()][1] += int(r.get("clicks") or 0)
                except (TypeError, ValueError):
                    continue
    except OSError:
        return {}
    return {k: (v[0], v[1]) for k, v in agg.items()}


def ga4_by_asin(clicks: Iterable[dict], events: Iterable[dict],
                start: date | None = None, end: date | None = None) -> dict[str, tuple[int, int]]:
    """記事ページの (page_view, affiliate_click) を ASIN ごとに合計する。

    start / end を渡すと、date を持つ行はその期間 (両端込み) だけ数える。
    """
    def keep(r: dict) -> bool:
        return start is None or end is None or "date" not in r or _in(r.get("date"), start, end)

    agg: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for r in events:
        if r.get("eventName") != "page_view" or not keep(r):
            continue
        m = _ARTICLE_RE.match(str(r.get("pagePath") or ""))
        if m:
            agg[m.group(1).upper()][0] += int(r.get("eventCount", 0) or 0)
    for r in clicks:
        m = _ARTICLE_RE.match(str(r.get("pagePath") or ""))
        if m and keep(r):
            agg[m.group(1).upper()][1] += int(r.get("eventCount", 0) or 0)
    return {k: (v[0], v[1]) for k, v in agg.items()}


def _rate(num: int, den: int) -> str:
    return f"{num / den * 100:.1f}%" if den else "—"


def _per(num: int, den: int) -> str:
    return f"{num / den:.2f}" if den else "—"


def build_rows(attrs: dict[str, dict[str, str]], gsc: dict[str, tuple[int, int]],
               ga4: dict[str, tuple[int, int]], dim: str) -> list[list[Any]]:
    groups: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0, 0, 0, 0])
    per_article: dict[str, list[int]] = defaultdict(list)
    for asin, a in attrs.items():
        g = groups[a.get(dim, "不明")]
        per_article[a.get(dim, "不明")].append(ga4.get(asin, (0, 0))[1])
        imp, sclk = gsc.get(asin, (0, 0))
        pv, aclk = ga4.get(asin, (0, 0))
        g[0] += 1
        g[1] += 1 if aclk else 0
        g[2] += imp
        g[3] += sclk
        g[4] += pv
        g[5] += aclk
    order = {label: i for i, (label, _, _) in enumerate(PRICE_BANDS)}
    rows = []
    for label, (n, n_clicked, imp, sclk, pv, aclk) in sorted(
            groups.items(), key=lambda kv: (order.get(kv[0], 99), -kv[1][0], kv[0])):
        top5 = sum(sorted(per_article[label], reverse=True)[:TOP_N])
        rows.append([label, n, _rate(n_clicked, n), imp, sclk, _rate(sclk, imp), pv,
                     aclk, _rate(aclk, pv), _per(aclk, n), _rate(top5, aclk)])
    return rows


TOP_N = 5
HEADER = ["区分", "記事", "購入クリックあり", "検索の表示", "検索クリック", "検索 CTR",
          "page_view", "購入クリック", "購入クリック / PV", "記事あたり購入クリック",
          f"上位 {TOP_N} 本の割合"]


def table_article_types(clicks: list[dict], events: list[dict], start: date, end: date,
                        repo_root: pathlib.Path, gsc_path: pathlib.Path | None = None,
                        attrs: dict[str, dict[str, str]] | None = None) -> list[str]:
    """表 (j) の Markdown の行。clicks / events は期間で絞り済みの GA4 の行。"""
    gsc_path = gsc_path or repo_root / "data" / "analytics" / "history" / "gsc_by_page.jsonl"
    gsc = gsc_by_asin(gsc_path, start, end)
    ga4 = ga4_by_asin(clicks, events, start, end)
    if attrs is None:
        attrs = load_article_attrs(repo_root)
    out: list[str] = [
        "記事の区分は今の状態 (最新の記事ファイル・価格の最新の観測)。購入クリックは記事ページの"
        " `affiliate_click`。「上位 5 本の割合」が高い区分は、少数の記事の結果で決まっている"
        "（買えない在庫切れ・予約の商品の在庫探しのクリックも含む。売上かどうかはこの表では分からない）",
    ]
    if not gsc:
        out.append("⚠️ 検索のデータ (gsc_by_page) が読めないか、この期間の行がありません。検索の列は 0 です")
    for dim, title in DIMENSIONS:
        out += ["", f"**{title}**", ""]
        rows = build_rows(attrs, gsc, ga4, dim)
        out.append("| " + " | ".join(HEADER) + " |")
        out.append("|" + "|".join(["---"] + ["---:"] * (len(HEADER) - 1)) + "|")
        for r in rows:
            out.append("| " + " | ".join(str(c) for c in r) + " |")
    return out


def main(argv: list[str] | None = None) -> int:
    """手元で試す: GA4 の行 (fetch_ga4_affiliate_clicks.py --out) と期間を渡して表を出す。"""
    import argparse
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--rows", required=True)
    p.add_argument("--start", required=True)
    p.add_argument("--end", required=True)
    p.add_argument("--repo-root", default=str(pathlib.Path(__file__).resolve().parent.parent))
    p.add_argument("--gsc", default=None)
    args = p.parse_args(argv)
    start, end = date.fromisoformat(args.start), date.fromisoformat(args.end)
    clicks, events = [], []
    for line in pathlib.Path(args.rows).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        if not _in(r.get("date"), start, end):
            continue
        (events if "eventName" in r else clicks).append(r)
    root = pathlib.Path(args.repo_root)
    print("\n".join(table_article_types(clicks, events, start, end, root,
                                        pathlib.Path(args.gsc) if args.gsc else None)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
