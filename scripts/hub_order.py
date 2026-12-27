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

点が違う商品の上下は、この決まりでは変わらない。点の計算にも入れない。

- **締め日**は前の月末。切り替えは毎月 5 日 (検索データが数日遅れて届くため)。日付だけから決まるので、
  月に 1 回、ひとりでに切り替わる。定時処理は要らない
- **出た日**は、記事の日付と検索に初めて出た日の早いほう。記事の日付だけで見ると、書き直した記事が
  新しい商品の扱いになる
- 検索データ (``data/analytics/history/gsc_by_page.jsonl``) は private の置き場にある
  (``private_analytics.py``)。無いときは 2 → 3 の順で並べ、警告を出す
- **段の数字は出力に書かない** (検索の実績は public に出さない)
"""
from __future__ import annotations

import json
import logging
import re
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Iterable

from page_scores import DEFAULT_ARTICLES_DIR, REPO_ROOT, _same_dir
from ranking_dates import today_jst

logger = logging.getLogger(__name__)

VOICES_DIR = REPO_ROOT / "hugo" / "data" / "voices"
VIEWS_PATH = REPO_ROOT / "data" / "analytics" / "history" / "gsc_by_page.jsonl"

WINDOW_DAYS = 90
MIN_LIVE_DAYS = 14
CLICK_WEIGHT = 10
TIER_CUTS = (0.02, 0.1, 0.5, 2.0)
NEW_DAYS = 28
NEW_TIER = 3
SWITCH_DAY = 5
NO_PRICE = 10 ** 9

_PAGE_RE = re.compile(r"^https?://navi\.omcha\.jp/products/([0-9a-z]{10})/?(?:[?#].*)?$")
_ARTICLE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})-([0-9A-Z]{10})\.json$")


def tie_key(rec: Any) -> tuple[int, int, int]:
    """同じ点の中の並び (小さいほど上)。``annotate`` をかけていない record は値段だけで並ぶ。"""
    return (-(getattr(rec, "view_tier", 0) or 0), 0 if getattr(rec, "has_voice", False) else 1,
            rec.best_price or NO_PRICE)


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


def load_views(path: Path, closing: date) -> tuple[dict[str, float], dict[str, date]] | None:
    """``({ASIN: 表示 + 10 × クリック}, {ASIN: 検索に初めて出た日})``。期間の行が 1 つも無ければ None。"""
    if not path.exists():
        return None
    lo, hi = (closing - timedelta(days=WINDOW_DAYS - 1)).isoformat(), closing.isoformat()
    score: dict[str, float] = {}
    first: dict[str, str] = {}
    in_window = False
    with path.open(encoding="utf-8") as f:
        for line in f:
            try:
                row = json.loads(line)
                day, m = str(row["date"]), _PAGE_RE.match(str(row["page"]))
            except (ValueError, KeyError, TypeError):
                continue
            if lo <= day <= hi:
                in_window = True
            if not m:
                continue
            asin = m.group(1).upper()
            if day < first.get(asin, "9999"):
                first[asin] = day
            if lo <= day <= hi:
                score[asin] = (score.get(asin, 0.0) + (row.get("impressions") or 0)
                               + CLICK_WEIGHT * (row.get("clicks") or 0))
    if not in_window:
        return None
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


def annotate(records: Iterable[Any], articles_dir: Path, *, today: date | None = None,
             voices_dir: Path | None = None, views_path: Path | None = None) -> bool:
    """record に ``view_tier`` と ``has_voice`` を付ける。検索データを使えたら True。

    既定の置き場は、本番の記事ディレクトリのときだけ読む (テストや別の場所での実行が、手元の
    検索データに左右されないように。``page_scores.load_for`` と同じ考え方)。
    """
    if _same_dir(articles_dir, DEFAULT_ARTICLES_DIR):
        voices_dir, views_path = voices_dir or VOICES_DIR, views_path or VIEWS_PATH
    if voices_dir is None or views_path is None:
        return False
    today = today or today_jst()
    closing = closing_date(today)
    voices = load_voices(voices_dir, today)
    views = load_views(views_path, closing)
    if views is None:
        logger.warning("hub_order: 検索データ (%s) が無い。同じ点の商品は「声がある → 安い」の順で並べる",
                       Path(views_path).name)
    dates = article_dates(Path(articles_dir)) if views else {}
    for rec in records:
        rec.has_voice = rec.asin in voices
        if views is None:
            rec.view_tier = 0
            continue
        score, first = views
        born = min((d for d in (dates.get(rec.asin), first.get(rec.asin)) if d), default=None)
        rec.view_tier = view_tier(score.get(rec.asin, 0.0), born, closing)
    return views is not None
