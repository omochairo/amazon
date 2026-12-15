"""detect_opportunity_pages.py

GSC weekly JSON から「2 ページ目に居て 1 ページ目に押し上げられそうな
機会記事」を抽出し、`data/analytics/opportunity_pages.json` に書き出す
read-only スクリプト (A-2, epic #1356)。

検出条件:
- 11.0 <= position <= MAX_POSITION (default 20.0)
- impressions >= MIN_IMPRESSIONS (default 100, A-1 より高めに設定して機会度の強い記事に絞る)
- top_n (default 5) のみ出力

機会記事の typical な改善経路:
- 内部リンク追加 (関連 brand hub / pillar から流入を厚くする)
- H2/H3 に検索クエリ語を取り込み topical relevance を上げる
- 関連記事セクションを末尾に追加

副作用ゼロ。記事生成パイプラインに触れない。

Issue: https://github.com/omochairo/amazon/issues/1356 (epic E1 / A-2)
"""
from __future__ import annotations

import argparse
import json
import logging
import pathlib
import sys
from typing import Any

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import asin_redirects  # noqa: E402
import sitemap_pages  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("detect_opportunity_pages")

DEFAULT_IN = "data/analytics/gsc_weekly.json"
DEFAULT_OUT = "data/analytics/opportunity_pages.json"
# 閾値の較正 (2026-09-01・#5941 / amazon-navi-brain#18)
#
# この検出器は 4 週連続で 0 件だった。**「該当が無い」のではなく「閾値に届く母数が
# 存在しない」**状態だったことが、private 側 (brain#18) の閾値スイープで分かった。
# サイトの実寸に対して閾値が大きすぎた (絶対値は private。数値は brain#18 を見ること)。
#
# 下げただけではまた同じことが起きるので、`eligible` (= 量のしきい値を通った母数) を
# `detected` と別に出す。**eligible == 0 は「母数が無い」、eligible > 0 かつ
# detected == 0 は「母数はあるが選別条件で落ちている」**で、同じ「0 件」でも処方が
# 逆になる (前者は閾値、後者はサイト側)。判定は check_detector_eligibility.py。
DEFAULT_MIN_IMPRESSIONS = 20
DEFAULT_MIN_POSITION = 11.0
DEFAULT_MAX_POSITION = 20.0
DEFAULT_MAX_RESULTS = 5
# 既知クエリ imp の下限 (amazon-navi-brain#128)
#
# by_combo に出るクエリの imp 合計がこれ未満のページは起票しない。理由と
# truncated_combos の週に当てない理由は detect_low_ctr_pages.py の同名定数を見ること
# (A-1 と A-2 で同じ値を使う。スイープは両方まとめて brain#128)。
DEFAULT_MIN_KNOWN_QUERY_IMP = 5
DEFAULT_TOP_QUERIES_PER_PAGE = 5


def collect_top_queries_by_page(by_combo: list[dict], n: int) -> dict[str, list[dict]]:
    """page -> top N クエリ。A-1 と同形式。"""
    grouped: dict[str, list[dict]] = {}
    for row in by_combo:
        page = row.get("page")
        if not page:
            continue
        grouped.setdefault(page, []).append({
            "query": row.get("query", ""),
            "clicks": row.get("clicks", 0),
            "impressions": row.get("impressions", 0),
            "ctr": row.get("ctr", 0.0),
            "position": row.get("position", 0.0),
        })
    for page, qs in grouped.items():
        qs.sort(key=lambda r: r["impressions"], reverse=True)
        grouped[page] = qs[:n]
    return grouped


def sum_known_query_impressions(by_combo: list[dict]) -> dict[str, int]:
    """page URL -> by_combo に出ているクエリの impressions 合計。

    top_queries (上位 N 件) ではなく全行で数える。GSC が匿名化したクエリの分は
    by_page の impressions には入るがここには入らない。
    """
    known: dict[str, int] = {}
    for row in by_combo:
        page = row.get("page")
        if not page:
            continue
        known[page] = known.get(page, 0) + (row.get("impressions", 0) or 0)
    return known


def detect(gsc: dict[str, Any], *,
           min_impressions: int = DEFAULT_MIN_IMPRESSIONS,
           min_position: float = DEFAULT_MIN_POSITION,
           max_position: float = DEFAULT_MAX_POSITION,
           max_results: int = DEFAULT_MAX_RESULTS,
           top_queries_per_page: int = DEFAULT_TOP_QUERIES_PER_PAGE,
           min_known_query_imp: int = DEFAULT_MIN_KNOWN_QUERY_IMP,
           retired: frozenset[str] = frozenset(),
           listed: frozenset[str] | None = None) -> dict[str, Any]:
    queries_by_page = collect_top_queries_by_page(
        gsc.get("by_combo", []), top_queries_per_page,
    )
    known_by_page = sum_known_query_impressions(gsc.get("by_combo", []))
    # rowLimit に張り付いた週は行の合計が下限値でしかないので、既知 imp で落とさない。
    known_gate_applied = not gsc.get("totals", {}).get("truncated_combos", False)
    if not known_gate_applied:
        logger.warning("by_combo is truncated (truncated_combos=true); "
                       "min_known_query_imp gate skipped this run")

    detected = []
    eligible = 0
    dropped_low_known = []
    for row in gsc.get("by_page", []):
        page = row.get("page")
        impressions = row.get("impressions", 0)
        position = row.get("position", 0.0)
        if not page or impressions < min_impressions:
            continue
        if asin_redirects.is_retired_page(page, retired):
            continue  # もう転送してあるページ。直す対象が無い
        if sitemap_pages.is_unlisted(page, listed):
            continue  # noindex・転送・別ページへ寄せた URL（sitemap に無い）。直す対象が無い
        eligible += 1
        if position < min_position or position > max_position:
            continue
        known = known_by_page.get(page, 0)
        if known_gate_applied and known < min_known_query_imp:
            dropped_low_known.append(page)
            continue
        detected.append({
            "page": page,
            "clicks": row.get("clicks", 0),
            "impressions": impressions,
            "ctr": row.get("ctr", 0.0),
            "position": position,
            "known_query_impressions": known,
            "top_queries": queries_by_page.get(page, []),
        })

    # 上限で切る前に落とす。落としたページの枠を、材料のあるページが使えるようにする。
    detected.sort(key=lambda r: r["impressions"], reverse=True)
    logger.info("eligible=%d, matched=%d, dropped_low_known_query_imp=%d (min=%d, applied=%s)",
                eligible, len(detected) + len(dropped_low_known), len(dropped_low_known),
                min_known_query_imp, known_gate_applied)
    detected = detected[:max_results]

    return {
        "source_range": gsc.get("range"),
        "params": {
            "min_impressions": min_impressions,
            "min_position": min_position,
            "max_position": max_position,
            "max_results": max_results,
            "min_known_query_imp": min_known_query_imp,
        },
        "eligible": eligible,
        "known_query_gate_applied": known_gate_applied,
        "dropped_low_known_query_imp": len(dropped_low_known),
        "detected": detected,
    }


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--input", default=DEFAULT_IN)
    p.add_argument("--out", default=DEFAULT_OUT)
    p.add_argument("--min-impressions", type=int, default=DEFAULT_MIN_IMPRESSIONS)
    p.add_argument("--min-position", type=float, default=DEFAULT_MIN_POSITION)
    p.add_argument("--max-position", type=float, default=DEFAULT_MAX_POSITION)
    p.add_argument("--max-results", type=int, default=DEFAULT_MAX_RESULTS)
    p.add_argument("--min-known-query-imp", type=int, default=DEFAULT_MIN_KNOWN_QUERY_IMP,
                   help="by_combo に出るクエリの imp 合計がこれ未満のページは出さない (0 で無効)")
    p.add_argument("--no-sitemap", action="store_true",
                   help="本番の sitemap を読まない（載っていない noindex・転送のページも挙げる）")
    args = p.parse_args()

    in_path = pathlib.Path(args.input)
    if not in_path.exists():
        logger.error("input not found: %s", in_path)
        return 2
    gsc = json.loads(in_path.read_text(encoding="utf-8"))

    result = detect(
        gsc,
        retired=asin_redirects.retired_asins(asin_redirects.load()),
        listed=None if args.no_sitemap else sitemap_pages.load(),
        min_impressions=args.min_impressions,
        min_position=args.min_position,
        max_position=args.max_position,
        max_results=args.max_results,
        min_known_query_imp=args.min_known_query_imp,
    )

    out = pathlib.Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info("wrote %s (%d opportunity pages)", out, len(result["detected"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
