#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""検索にも読者にも一度も出ていない商品ページを一覧にする (navi-brain#301・K 2026-12-30)。

記事は消さない・noindex にしない (K 2026-11-13) の例外は「アクセスも検索の表示も全く無いページ」だけ。
次の全部に当たる商品ページを ``data/no_search_pages.json`` に書く。``build_post.py`` がこの一覧の
ページに ``noSearch: true`` を付け、``noindex, follow`` になって sitemap から外れる。ページは残る
(URL・一覧からのリンク・購入ボタンは今のまま)。

- 今の記事の日付から WINDOW_DAYS 日以上たっている (書き直すと記事の日付が新しくなり、一覧から外れる)
- 直近 WINDOW_DAYS 日の Google 検索の表示が 0
- 直近 WINDOW_DAYS 日の日本からの閲覧が 0 (海外のボットの閲覧は数えない)

一覧は毎回作り直す。閲覧が 1 回でも出たページは次の回で外れ、元に戻る。

データが欠けているときに大量のページを外さないため、次のときは何も書かずに失敗で終わる:
検索・閲覧のどちらかに出ている商品ページが、対象になりうるページの MIN_SEEN_SHARE に届かない。
1 回に足すのは MAX_ADD 本まで、全体の MAX_SHARE まで (古い記事から)。

入力 (fetch_gsc.py / fetch_ga4.py の出力) は GSC / GA4 の値を含むので、リポジトリに置かず一時フォルダで
渡す。出力は ASIN だけで、数値を含まない。ログも本数だけ。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path

OUT = Path("data/no_search_pages.json")
ARTICLES = Path("data/articles")
WINDOW_DAYS = 120
MAX_ADD = 60
VIEW_ROWS_LIMIT = 25000  # 72-no-search-pages.yml の --top-n と同じ
MAX_SHARE = 0.15
# 対象になりうるページのうち、出ているはずの割合の下限
MIN_SEEN_SHARE = {"検索": 0.5, "閲覧": 0.2}
_ARTICLE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})-([0-9A-Za-z]{10})\.json$")
_PAGE_RE = re.compile(r"/products/([0-9a-z]{10})(?:[/?#]|$)", re.IGNORECASE)


class DataError(RuntimeError):
    pass


def load(path=OUT) -> set[str]:
    """一覧の ASIN (大文字)。無い・壊れているときは空 (= どのページも今までどおり)。"""
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
        return {a.upper() for a in d["asins"] if isinstance(a, str)}
    except (OSError, ValueError, KeyError, TypeError):
        return set()


def article_dates(articles_dir) -> dict[str, dt.date]:
    """{ASIN: 今の記事の日付}。同じ商品に複数あれば新しいほう。"""
    out: dict[str, dt.date] = {}
    for p in Path(articles_dir).glob("*.json"):
        m = _ARTICLE_RE.match(p.name)
        if m:
            day, asin = dt.date.fromisoformat(m.group(1)), m.group(2).upper()
            out[asin] = max(day, out.get(asin, day))
    return out


def _check_range(d, name, today):
    r = d.get("range") or {}
    try:
        start, end = dt.date.fromisoformat(r["start"]), dt.date.fromisoformat(r["end"])
    except (KeyError, TypeError, ValueError):
        raise DataError(f"{name} の期間が読めない") from None
    if (end - start).days + 1 < WINDOW_DAYS or (today - end).days > 7:
        raise DataError(f"{name} の期間が足りない・古い")


def seen_in_search(gsc, today) -> set[str]:
    _check_range(gsc, "検索", today)
    if (gsc.get("totals") or {}).get("truncated_pages"):
        raise DataError("検索のページの行が上限で切れている")
    return {m.group(1).upper() for r in gsc.get("by_page") or []
            if r.get("impressions") and (m := _PAGE_RE.search(str(r.get("page") or "")))}


def seen_by_readers(ga4, today) -> set[str]:
    _check_range(ga4, "閲覧", today)
    japan = ga4.get("navi_japan")
    if not isinstance(japan, dict) or not japan.get("by_page"):
        raise DataError("日本からの閲覧が取れていない")
    if len(japan["by_page"]) >= VIEW_ROWS_LIMIT:
        raise DataError("閲覧のページの行が上限で切れている")
    return {m.group(1).upper() for r in japan["by_page"]
            if r.get("screenPageViews") and (m := _PAGE_RE.search(str(r.get("pagePath") or "")))}


def judge(dates, searched, read, previous, today) -> tuple[list[str], dict]:
    old = {a for a, d in dates.items() if (today - d).days >= WINDOW_DAYS}
    if not old:
        return [], {"old": 0, "match": 0, "kept": 0, "added": 0, "released": len(previous), "waiting": 0}
    for name, seen in (("検索", searched), ("閲覧", read)):
        if len(old & seen) < MIN_SEEN_SHARE[name] * len(old):
            raise DataError(f"{name}に出ている商品ページが少なすぎる。データの欠けを疑い、何も変えない")
    match = old - searched - read
    kept = match & previous
    room = max(0, min(MAX_ADD, int(len(dates) * MAX_SHARE) - len(kept)))
    new = sorted(match - previous, key=lambda a: (dates[a], a))
    added = new[:room]
    return sorted(kept | set(added)), {
        "old": len(old), "match": len(match), "kept": len(kept), "added": len(added),
        "released": len(previous - kept), "waiting": len(new) - len(added)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--gsc", required=True)
    ap.add_argument("--ga4", required=True)
    ap.add_argument("--articles", default=str(ARTICLES))
    ap.add_argument("--out", default=str(OUT))
    ap.add_argument("--today", default="")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    today = dt.date.fromisoformat(a.today) if a.today else dt.date.today()
    try:
        gsc = json.loads(Path(a.gsc).read_text(encoding="utf-8"))
        ga4 = json.loads(Path(a.ga4).read_text(encoding="utf-8"))
        asins, n = judge(article_dates(a.articles), seen_in_search(gsc, today),
                         seen_by_readers(ga4, today), load(a.out), today)
    except (OSError, ValueError, DataError) as e:
        print(f"::error::no-search-pages: {e}")
        return 1
    print(f"no-search-pages: {WINDOW_DAYS} 日以上前の記事 {n['old']}・条件に当たる {n['match']}・"
          f"続ける {n['kept']}・足す {n['added']}・戻す {n['released']}・次回以降 {n['waiting']}")
    if not a.dry_run:
        Path(a.out).write_text(json.dumps(
            {"note": "scripts/no_search_pages.py が作る。手で直さない (navi-brain#301)", "asins": asins},
            ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
