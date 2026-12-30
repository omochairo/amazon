"""scripts/backfill_analytics_history.py

18-analytics-daily.yml (#1357 B-0) の停止期間中に欠けた日次 GA4/GSC history を
1日ずつ個別に fetch し、data/analytics/history/*.jsonl へ append するバックフィル
専用スクリプト。

背景: fetch_ga4.fetch() / fetch_gsc.fetch() は --days N で「基準日からN日前まで」の
1レンジしか取れず、date 次元を持たない集計クエリのため、複数日の欠損を1回の呼び出しで
分解して取ることができない。本スクリプトは対象日ごとに --end-date 相当の値を渡して
1日単位で個別に fetch_ga4 / fetch_gsc を呼び出し、append_analytics_history の
process_ga4 / process_gsc (idempotent, seen_dates.json 管理) にそのまま乗せる。

GA4 / GSC(navi) / GSC(WP omcha.jp) の 3 レーンは互いに独立して backfill 可能
(該当の credentials / site-url が無ければそのレーンだけ skip)。個別日の fetch が例外を
投げても他の日・他のレーンには影響させず、ログを残して続行する。

WP レーンの用途 (2026-07-26 追加):
  GSC を navi のみで計測していた期間は、トラフィックの ~97% を占める omcha.jp の
  impressions / position が一切残っていない。GSC Search Analytics API は約16ヶ月
  遡れるので、GSC_SITE_URL_WP を設定したあと --site-url-wp でまとめて過去分を取得すれば、
  過去のアクセス変動を「順位落ち / 需要減」に事後的に切り分けられる。
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import pathlib
import sys
import tempfile
import time
from datetime import date, timedelta

from scripts.append_analytics_history import (
    DEFAULT_HISTORY_DIR,
    GA4_PAGES_FILE,
    GA4_TOTALS_FILE,
    GSC_BY_PAGE_FILE,
    GSC_BY_QUERY_FILE,
    GSC_LANE_NAVI,
    GSC_TOTALS_FILE,
    GSC_LANE_WP,
    SEEN_DATES_FILENAME,
    load_seen_dates,
    process_ga4,
    process_gsc,
    save_seen_dates,
)
from scripts.fetch_ga4 import fetch as fetch_ga4
from scripts.fetch_gsc import fetch as fetch_gsc

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("backfill_analytics_history")


def _date_range(start: date, end: date):
    d = start
    while d <= end:
        yield d
        d += timedelta(days=1)


def run(start: date, end: date, history_dir: pathlib.Path, args: argparse.Namespace) -> int:
    """[start, end] (inclusive) を1日ずつ backfill する。appendした総行数を返す。"""
    seen_path = history_dir / SEEN_DATES_FILENAME
    seen = load_seen_dates(seen_path)

    have_gsc_auth = bool(args.client_id and args.client_secret and args.refresh_token)
    do_ga4 = bool(args.property_id and args.sa_json)
    do_gsc = bool(args.site_url and have_gsc_auth)
    do_gsc_wp = bool(args.site_url_wp and have_gsc_auth)
    if not do_ga4:
        logger.warning("GA4 credentials missing — GA4 backfill will be skipped")
    if not do_gsc:
        logger.warning("GSC credentials missing — GSC (navi) backfill will be skipped")
    if not do_gsc_wp:
        logger.info("--site-url-wp not given — WP (omcha.jp) GSC backfill will be skipped")

    dates = list(_date_range(start, end))
    total = 0
    for i, d in enumerate(dates):
        d_iso = d.isoformat()
        if do_ga4:
            try:
                ga4 = fetch_ga4(args.property_id, args.sa_json, 1, args.top_n, end_date=d_iso,
                                inclusive_days=True)
                total += process_ga4(ga4, history_dir, seen)
            except Exception:
                logger.exception("ga4 backfill failed for %s — skipping this date", d_iso)
        if do_gsc:
            try:
                gsc = fetch_gsc(args.site_url, args.client_id, args.client_secret,
                                args.refresh_token, 1, 0, end_date=d_iso, start_date=d_iso,
                                top_page=args.top_page)
                total += process_gsc(gsc, history_dir, seen, GSC_LANE_NAVI)
            except Exception:
                logger.exception("gsc backfill failed for %s — skipping this date", d_iso)
        if do_gsc_wp:
            try:
                gsc_wp = fetch_gsc(args.site_url_wp, args.client_id, args.client_secret,
                                   args.refresh_token, 1, 0, end_date=d_iso, start_date=d_iso)
                total += process_gsc(gsc_wp, history_dir, seen, GSC_LANE_WP)
            except Exception:
                logger.exception("gsc(wp) backfill failed for %s — skipping this date", d_iso)
        # 途中で中断されても直前までの日付が失われないよう都度保存
        save_seen_dates(seen_path, seen)
        if args.sleep_seconds and i < len(dates) - 1:
            time.sleep(args.sleep_seconds)

    return total


FETCH_TRIES = 3


def _fetch_gsc_day(args: argparse.Namespace, d_iso: str) -> dict:
    return fetch_gsc(args.site_url, args.client_id, args.client_secret, args.refresh_token,
                     1, 0, end_date=d_iso, start_date=d_iso, top_page=args.top_page)


def _fetch_ga4_day(args: argparse.Namespace, d_iso: str) -> dict:
    return fetch_ga4(args.property_id, args.sa_json, 1, args.top_n, end_date=d_iso, inclusive_days=True)


def _fetch_one_day(args: argparse.Namespace, d_iso: str, fetch_day=_fetch_gsc_day) -> dict:
    for n in range(1, FETCH_TRIES + 1):
        try:
            data = fetch_day(args, d_iso)
            if not data.get("by_page"):
                raise RuntimeError(f"{d_iso} の by_page が空")
            return data
        except Exception:
            if n == FETCH_TRIES:
                raise
            logger.warning("fetch failed for %s (%d/%d) — retry", d_iso, n, FETCH_TRIES)
            time.sleep(args.sleep_seconds * 5 * n)
    raise AssertionError("unreachable")


def replace_gsc(start: date, end: date, history_dir: pathlib.Path, args: argparse.Namespace) -> int:
    """navi の GSC の [start, end] を 1 日窓で取り直し、既にある行と置き換える (navi-brain#301)。"""
    return _replace(start, end, history_dir, args, GSC_LANE_NAVI.seen_key,
                    (GSC_BY_QUERY_FILE, GSC_BY_PAGE_FILE, GSC_TOTALS_FILE), _fetch_gsc_day,
                    lambda data, d, seen: process_gsc(data, d, seen, GSC_LANE_NAVI))


def replace_ga4(start: date, end: date, history_dir: pathlib.Path, args: argparse.Namespace) -> int:
    """GA4 の [start, end] を 1 日窓で取り直し、既にある行と置き換える。

    2026-12-30 までの日次は「前日と、当日の途中まで」の 2 日窓で取っていた。"""
    return _replace(start, end, history_dir, args, "ga4", (GA4_PAGES_FILE, GA4_TOTALS_FILE),
                    _fetch_ga4_day, process_ga4)


def _replace(start: date, end: date, history_dir: pathlib.Path, args: argparse.Namespace,
             seen_key: str, names: tuple, fetch_day, process) -> int:
    """[start, end] を 1 日ずつ取り直し、``names`` の JSONL の同じ日の行と置き換える。

    全部の日が取れてから書く。途中で失敗したら例外のまま終わり、何も書かない (1 日窓と 2 日窓の行が
    混ざると、期間の合計がどちらの読み方でも合わなくなるため)。
    """
    seen_path = history_dir / SEEN_DATES_FILENAME
    seen = load_seen_dates(seen_path)
    days = [d.isoformat() for d in _date_range(start, end)]
    fresh = []
    for i, d_iso in enumerate(days):
        fresh.append(_fetch_one_day(args, d_iso, fetch_day))
        if args.sleep_seconds and i < len(days) - 1:
            time.sleep(args.sleep_seconds)

    with tempfile.TemporaryDirectory() as t:
        new_dir = pathlib.Path(t)
        new_seen: dict = {}
        total = sum(process(data, new_dir, new_seen) for data in fresh)
        target = set(days)
        merged = {}
        for name in names:
            old = history_dir / name
            lines = old.read_text(encoding="utf-8").splitlines() if old.exists() else []
            rows = [(json.loads(x)["date"], x) for x in lines if x.strip()]
            kept = [r for r in rows if r[0] not in target]
            path = new_dir / name
            if path.exists():
                kept += [(json.loads(x)["date"], x)
                         for x in path.read_text(encoding="utf-8").splitlines()]
            kept.sort(key=lambda r: r[0])  # 安定ソート: 同じ日の中の順は変えない
            merged[name] = "".join(x + "\n" for _, x in kept)
    for name, text in merged.items():
        (history_dir / name).write_text(text, encoding="utf-8", newline="\n")
    seen.setdefault(seen_key, {}).update(dict.fromkeys(days, True))
    save_seen_dates(seen_path, seen)
    return total


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--start-date", required=True, help="backfill開始日 (YYYY-MM-DD, inclusive)")
    p.add_argument("--end-date", required=True, help="backfill終了日 (YYYY-MM-DD, inclusive)")
    p.add_argument("--history-dir", default=DEFAULT_HISTORY_DIR)
    p.add_argument("--sleep-seconds", type=float, default=1.0,
                   help="API呼び出し間隔 (rate limit対策)")

    p.add_argument("--property-id", default=os.environ.get("GA4_PROPERTY_ID"))
    p.add_argument("--sa-json", default=os.environ.get("GA4_SA_JSON"))
    p.add_argument("--top-n", type=int, default=100)
    p.add_argument("--top-page", type=int, default=5000,
                   help="GSC (navi) の by_page の rowLimit。18-analytics-daily と同じ値")
    p.add_argument("--replace-gsc", action="store_true",
                   help="navi の GSC だけ、既にある日も 1 日窓で取り直して置き換える (navi-brain#301)")

    p.add_argument("--replace-ga4", action="store_true",
                   help="GA4 だけ、既にある日も 1 日窓で取り直して置き換える")

    p.add_argument("--site-url", default=os.environ.get("GSC_SITE_URL"),
                   help="GSC property / navi レーン (gsc_*.jsonl)")
    p.add_argument("--site-url-wp", default=os.environ.get("GSC_SITE_URL_WP"),
                   help="GSC property / WP omcha.jp レーン (gsc_wp_*.jsonl)。"
                        "未指定なら WP レーンのみ skip。GSC API は約16ヶ月遡れるため、"
                        "secret 設定後にここから過去分をまとめて取得できる")
    p.add_argument("--client-id", default=os.environ.get("GSC_OAUTH_CLIENT_ID"))
    p.add_argument("--client-secret", default=os.environ.get("GSC_OAUTH_CLIENT_SECRET"))
    p.add_argument("--refresh-token", default=os.environ.get("GSC_OAUTH_REFRESH_TOKEN"))
    args = p.parse_args()

    start = date.fromisoformat(args.start_date)
    end = date.fromisoformat(args.end_date)
    if start > end:
        logger.error("--start-date must be <= --end-date")
        return 2

    if not (args.property_id and args.sa_json) and not (
        (args.site_url or args.site_url_wp)
        and args.client_id and args.client_secret and args.refresh_token
    ):
        logger.error("Neither GA4 nor GSC credentials provided — nothing to backfill")
        return 2

    history_dir = pathlib.Path(args.history_dir)
    if args.replace_gsc:
        if not (args.site_url and args.client_id and args.client_secret and args.refresh_token):
            logger.error("--replace-gsc には GSC の認証と site-url が要る")
            return 2
        total = replace_gsc(start, end, history_dir, args)
        logger.info("replaced gsc (navi): %s..%s, rows: %d", args.start_date, args.end_date, total)
        return 0
    if args.replace_ga4:
        if not (args.property_id and args.sa_json):
            logger.error("--replace-ga4 には GA4 の認証と property-id が要る")
            return 2
        total = replace_ga4(start, end, history_dir, args)
        logger.info("replaced ga4: %s..%s, rows: %d", args.start_date, args.end_date, total)
        return 0
    total = run(start, end, history_dir, args)
    logger.info("backfill done: %s..%s, total rows appended: %d",
                args.start_date, args.end_date, total)
    return 0


if __name__ == "__main__":
    sys.exit(main())
