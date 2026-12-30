"""点が同じ商品を並べる決まり (navi-brain#298 案 E)。

知育スコアは 14 種類の値しか取らないので、まとめページで隣り合う商品の多くは同じ点になる。
同じ点の中の並びは、このファイルだけで決める (ほかの場所に同じ式を書かない。
``scripts/tests/test_hub_order.py`` が見張る)。

同じ点の中の順:

1. **見られている段 (0〜4)**: 締め日までの 90 日の「検索の表示 + 10 × クリック」を、出ていた日数
   (最低 14 日) で割り、``TIER_CUTS`` で区切る。締め日の 28 日前より後に出た商品は、検索の実績が
   まだ無いだけなので段 3 以上とみなす。段で区切るのは、小さな差で並びが動かないようにするため
2. **購入者の声がある** (商品ページに出ている声。``show_until`` を過ぎたものは数えない)
3. **安い**

どの店でも値段が取れない商品 (買えない品) は、見られていても同じ点の最後に置く。

点が違う商品の上下は、この決まりでは変わらない。点の計算にも入れない。

- **締め日**は前の月末。切り替えは毎月 5 日 (検索データが数日遅れて届くため)。日付だけから決まるので、
  月に 1 回、ひとりでに切り替わる。定時処理は要らない
- **出た日**は、記事の日付と検索に初めて出た日の早いほう。記事の日付だけで見ると、書き直した記事が
  新しい商品の扱いになる
- 検索データ (``data/analytics/history/gsc_by_page.jsonl``) は private の置き場にある
  (``private_analytics.py``)。締め日まで届いていなければ前の締め日のまま並べる。無い・2 か月を超えて
  古いときは 2 → 3 の順で並べる。どちらも警告を出す
- **段の数字は出力に書かない** (検索の実績は public に出さない)
"""
from __future__ import annotations

import json
import logging
import re
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from page_scores import DEFAULT_ARTICLES_DIR, REPO_ROOT, _same_dir
from ranking_dates import today_jst

logger = logging.getLogger(__name__)

VOICES_DIR = REPO_ROOT / "hugo" / "data" / "voices"
VIEWS_PATH = REPO_ROOT / "data" / "analytics" / "history" / "gsc_by_page.jsonl"

WINDOW_DAYS = 90
MIN_LIVE_DAYS = 14
CLICK_WEIGHT = 10
# 2026-12-30 までは同じ日を 2 回数えた合計に対して (0.02, 0.1, 0.5, 2.0) だった (navi-brain#301)。段は変えずに半分にした
TIER_CUTS = (0.01, 0.05, 0.25, 1.0)
NEW_DAYS = 28
NEW_TIER = 3
SWITCH_DAY = 5
LAG_DAYS = 3        # 検索データの最後の日が、締め日よりこの日数まで前なら届いているとみなす
MAX_STEP_BACK = 2   # データが止まったとき、締め日を何か月前まで戻すか

_PAGE_RE = re.compile(r"^https?://navi\.omcha\.jp/products/([0-9a-z]{10})/?(?:[?#].*)?$")
_ARTICLE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})-([0-9A-Z]{10})\.json$")


def tie_key(rec: Any) -> tuple[int, int, int, int]:
    """同じ点の中の並び (小さいほど上)。``annotate`` をかけていない record は値段だけで並ぶ。"""
    return (0 if rec.best_price else 1, -(getattr(rec, "view_tier", 0) or 0), 0 if getattr(rec, "has_voice", False) else 1,
            rec.best_price or 0)


def rank_key(rec: Any) -> tuple[int, ...]:
    """知育スコアの高い順。同じ点なら ``tie_key``。"""
    return (-(rec.ivs_100 or 0),) + tie_key(rec)


def closing_date(today: date) -> date:
    """検索の実績を数える締め日。前の月末 (毎月 5 日に切り替わる)。"""
    ref = today - timedelta(days=SWITCH_DAY - 1)
    return ref.replace(day=1) - timedelta(days=1)


def view_tier(score: float, born: date | None, closing: date) -> int:
    """段 (0〜4)。``score`` は期間の「表示 + 10 × クリック」、``born`` は出た日 (不明なら古い商品とみなす)。"""
    start = closing - timedelta(days=WINDOW_DAYS - 1)
    since = max(born, start) if born else start
    per_day = score / max((closing - since).days + 1, MIN_LIVE_DAYS)
    tier = sum(per_day >= cut for cut in TIER_CUTS)
    if born and born > closing - timedelta(days=NEW_DAYS):
        tier = max(tier, NEW_TIER)
    return tier


def read_views(path: Path) -> list[tuple[str, str, float]]:
    """商品ページの行を ``(ASIN, 日付, 表示 + 10 × クリック)`` で返す。読めない行は飛ばす。

    配信ビルドの中で読むので、1 行壊れていてもビルドを落とさない。
    """
    rows = []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    for line in text.splitlines():
        try:
            row = json.loads(line)
            m = _PAGE_RE.match(str(row["page"]))
            if not m:
                continue
            day = date.fromisoformat(row["date"]).isoformat()
            rows.append((m.group(1).upper(), day,
                         float(row.get("impressions") or 0) + CLICK_WEIGHT * float(row.get("clicks") or 0)))
        except (ValueError, KeyError, TypeError):
            continue
    return rows


def usable_closing(rows: list[tuple[str, str, float]], today: date) -> date | None:
    """データが届いている締め日。届いていなければ 1 か月前の締め日に戻る (並びは先月のまま動かない)。

    途中で止まったデータで段を付けると、前からある商品だけが沈む。``MAX_STEP_BACK`` か月戻っても
    足りなければ None (検索データは使わない)。
    """
    last = max((day for _, day, _ in rows), default="")
    closing = closing_date(today)
    for _ in range(MAX_STEP_BACK + 1):
        if last >= (closing - timedelta(days=LAG_DAYS)).isoformat():
            return closing
        closing = closing.replace(day=1) - timedelta(days=1)
    return None


def sum_views(rows: list[tuple[str, str, float]], closing: date) -> tuple[dict[str, float], dict[str, date]]:
    """``({ASIN: 締め日までの 90 日の合計}, {ASIN: 検索に初めて出た日})``。"""
    lo, hi = (closing - timedelta(days=WINDOW_DAYS - 1)).isoformat(), closing.isoformat()
    score: dict[str, float] = {}
    first: dict[str, str] = {}
    for asin, day, value in rows:
        first[asin] = min(day, first.get(asin, day))
        if lo <= day <= hi:
            score[asin] = score.get(asin, 0.0) + value
    return score, {a: date.fromisoformat(d) for a, d in first.items()}


def article_dates(articles_dir: Path) -> dict[str, date]:
    """``{ASIN: 記事の日付}`` (ファイル名の日付。同じ商品の記事が複数あれば早いほう)。"""
    out: dict[str, date] = {}
    for path in articles_dir.glob("*.json"):
        m = _ARTICLE_RE.match(path.name)
        if not m:
            continue
        day = date.fromisoformat(m.group(1))
        if m.group(2) not in out or day < out[m.group(2)]:
            out[m.group(2)] = day
    return out


def load_voices(voices_dir: Path, today: date) -> set[str]:
    """商品ページに購入者の声が出ている ASIN (``buyer_voices.html`` と同じ条件)。"""
    out = set()
    for path in voices_dir.glob("*.json"):
        try:
            v = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if (isinstance(v, dict) and str(v.get("show_until") or "") >= today.isoformat()
                and (v.get("good") or v.get("concerns") or v.get("age"))):
            out.add(path.stem.upper())
    return out


def annotate(records: list[Any], articles_dir: Path, *, today: date | None = None,
             voices_dir: Path | None = None, views_path: Path | None = None) -> bool:
    """record に ``view_tier`` と ``has_voice`` を付ける。検索データを使えたら True。

    既定の置き場は、本番の記事ディレクトリのときだけ読む (テストや別の場所での実行が、手元の
    検索データに左右されないように。``page_scores.load_for`` と同じ考え方)。ほかの場所では、
    ``voices_dir`` と ``views_path`` の両方を渡したときだけ付ける。
    """
    if _same_dir(articles_dir, DEFAULT_ARTICLES_DIR):
        voices_dir, views_path = voices_dir or VOICES_DIR, views_path or VIEWS_PATH
    if voices_dir is None or views_path is None:
        return False
    today = today or today_jst()
    voices = load_voices(voices_dir, today)
    for rec in records:
        rec.has_voice, rec.view_tier = rec.asin in voices, 0
    rows = read_views(Path(views_path))
    closing = usable_closing(rows, today)
    if closing is None:
        logger.warning("hub_order: 検索データ (%s) が無いか古い。同じ点の商品は「声がある → 安い」の順で並べる",
                       Path(views_path).name)
        return False
    if closing != closing_date(today):
        logger.warning("hub_order: 検索データが %s まで届いていない。前の締め日 %s のまま並べる",
                       closing_date(today), closing)
    score, first = sum_views(rows, closing)
    dates = article_dates(Path(articles_dir))
    for rec in records:
        born = min((d for d in (dates.get(rec.asin), first.get(rec.asin)) if d), default=None)
        rec.view_tier = view_tier(score.get(rec.asin, 0.0), born, closing)
    return True
