"""legacy_used.py

2026-12-04 より前の価格履歴に混ざった **中古の価格** を、読むときに見分ける。

背景:
  amazon#12569 までは ``offersV2.listings.condition`` を取っておらず、新品の在庫が
  切れて中古が Buy Box を取ると、その価格を新品の価格として履歴に書いていた
  (例: 22,724 円の商品の中古 4,280 円が「最安値」になる)。12569 からは中古だけの
  ときは ``price: null`` + ``used_price`` + ``condition`` で記録するが、それより前の
  行には condition が無い。

方針 (2026-12-04 に agy・Codex と検討して確定):
  - 履歴ファイルは書き換えない (append-only・2 レーンの単独書き込みを壊さない)。
    読むときに毎回判定するので、判定を直せば全ページが直る。
  - 対象は「切替 (``CUTOVER``) 後の最初の観測が中古だった」ASIN だけ。その観測は
    切替から ``TRIGGER_WINDOW`` 以内であること (後から中古になった商品の、ずっと
    前の新品の値下げを巻き込まないため)。
  - 最初の中古の観測から ``LOOKBACK`` まで遡る。途中に新品の在庫を示す行
    (「在庫あり」「残り N 点」N>=2) か、``OOS_GAP`` を超える在庫切れがあれば
    そこで止める (その前は別の売られ方の期間)。
  - 遡った範囲のうち、次のどちらかを「中古の疑い」とする:
      A. 切替後に観測した中古の価格と 1 円まで一致する
      B. 範囲の末尾から続く、A か「直前 ``LOOKBACK`` の新品の中央値の
         ``TAIL_RATIO`` 倍以下」だけでできた最長のかたまり (中古の出品者が
         入れ替わって値段が毎回違う B07NVJLSVQ 型を拾う)
  - 中古の疑いの行は新品価格の統計 (最安・最高・過去最安値・ふだんの価格・
    スパーク) から外し、グラフでは切替後の中古の観測と同じく「新品なし」
    (在庫切れの点線) として描く。
  - 判定できない ASIN の古い安値は消さない。商品ページの最安値が切替前で、
    直前の中央値の ``NOTE_RATIO`` 倍以下と極端に安いときだけ注記を出す
    (``needs_legacy_note``)。

在庫の判定 (stock_status) はこのモジュールを通さない。疑いの行は「中古が
売られていた」記録であり、在庫の有無の根拠としては今までどおり読む。
"""
from __future__ import annotations

import json
import pathlib
import re
import statistics
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

import amazon_condition

# 12569 のマージ後、condition を記録し始めた時刻 (これより前の行に condition は無い)
CUTOVER = datetime(2026, 12, 4, 7, 18, tzinfo=timezone.utc)
TRIGGER_WINDOW = timedelta(days=7)
LOOKBACK = timedelta(days=45)
OOS_GAP = timedelta(days=7)
TAIL_RATIO = 0.80
MEDIAN_MIN_POINTS = 3
NOTE_RATIO = 0.6

_REMAINING_RE = re.compile(r"残り\s*(\d+)\s*点")


def parse_ts(value: Any) -> Optional[datetime]:
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _positive_int(value: Any) -> Optional[int]:
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return None


def _lane_text(root: Optional[pathlib.Path], asin: str) -> str:
    if root is None:
        return ""
    p = pathlib.Path(root) / f"{asin.upper()}.jsonl"
    try:
        return p.read_text(encoding="utf-8")
    except OSError:
        return ""


def _parse_lane(text: str) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(rec, dict) or rec.get("source") != "amazon":
            continue
        dt = parse_ts(rec.get("ts"))
        if dt is None:
            continue
        rows.append({
            "ts": rec["ts"],
            "dt": dt,
            "price": _positive_int(rec.get("price")),
            "used_price": _positive_int(rec.get("used_price")),
            "condition": rec.get("condition"),
            "availability": rec.get("availability") if isinstance(rec.get("availability"), str) else None,
        })
    return rows


def _merge_lanes(*lanes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    seen: Set[Tuple[str, Any, Any]] = set()
    merged: List[Dict[str, Any]] = []
    for lane in lanes:
        for r in lane:
            key = (r["ts"], r["price"], r["used_price"])
            if key in seen:
                continue
            seen.add(key)
            merged.append(r)
    merged.sort(key=lambda r: r["dt"])
    return merged


def _is_used_row(r: Dict[str, Any]) -> bool:
    return (r["price"] is None and r["used_price"] is not None
            and isinstance(r["condition"], str)
            and not amazon_condition.is_new(r["condition"]))


def _new_signal(availability: Optional[str]) -> bool:
    """新品の在庫を示す文言か (「在庫あり」・「残り N 点」で N>=2)。

    中古の出品は 1 点ものが多く「残り 1 点」になる。ここに当たる行より前は
    新品が売られていた期間とみなし、遡るのを止める。"""
    av = availability or ""
    if av.startswith("在庫あり"):
        return True
    m = _REMAINING_RE.search(av)
    return bool(m and int(m.group(1)) >= 2)


def detect_suspects(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """2 レーンをマージした行 (``_read_lane`` の形、dt 昇順) から中古の疑いの行を返す。"""
    # 切替後の最初の「売られていた」観測 (新品の価格か中古の価格)。在庫切れの行は
    # どちらとも言わないので飛ばす (在庫切れ → 中古、の順でも判定する)
    after = [r for r in rows if r["dt"] >= CUTOVER
             and (r["price"] is not None or _is_used_row(r))]
    if not after:
        return []
    first = after[0]
    if not _is_used_row(first) or first["dt"] - CUTOVER > TRIGGER_WINDOW:
        return []
    used_prices: Set[int] = set()
    for r in after:
        if not _is_used_row(r):
            break
        used_prices.add(r["used_price"])
    trig = first["dt"]
    # 切替後・最初の中古より前の在庫切れは、切替前から続く在庫切れの一部として長さに数える
    post_oos = [r["dt"] for r in rows if CUTOVER <= r["dt"] < trig and r["price"] is None]

    legacy = [r for r in rows if r["dt"] < CUTOVER]
    lower = trig - LOOKBACK
    window: List[Dict[str, Any]] = []
    # 在庫切れの長さ = 在庫切れの最初の観測 〜 その次の観測 (価格の行か最初の中古の観測)。
    # 記録は変化点だけなので、最後の在庫切れの行から測ると長い在庫切れを短く見誤る。
    next_dt = trig
    oos_earliest: Optional[datetime] = post_oos[0] if post_oos else None
    for r in reversed(legacy):
        if r["dt"] < lower:
            break
        if r["price"] is not None:
            if _new_signal(r["availability"]):
                break
            if oos_earliest is not None and next_dt - oos_earliest > OOS_GAP:
                break
            oos_earliest = None
            next_dt = r["dt"]
            window.append(r)
        else:
            oos_earliest = r["dt"]
    window.reverse()
    if not window:
        return []

    a_ids = {id(r) for r in window if r["price"] in used_prices}
    priced = [r for r in legacy if r["price"] is not None]
    tail_start = len(window)
    for k in range(len(window)):
        kt = window[k]["dt"]
        tail_ids = {id(r) for r in window[k:]}
        before = [r["price"] for r in priced
                  if kt - LOOKBACK <= r["dt"] < kt and id(r) not in a_ids and id(r) not in tail_ids]
        if len(before) < MEDIAN_MIN_POINTS:
            continue
        median = statistics.median(before)
        if all(id(r) in a_ids or r["price"] <= TAIL_RATIO * median for r in window[k:]):
            tail_start = k
            break
    b_ids = {id(r) for r in window[tail_start:]}
    return [{"ts": r["ts"], "price": r["price"]}
            for r in window if id(r) in a_ids or id(r) in b_ids]


def suspect_points(asin: str, *roots: Optional[pathlib.Path]) -> List[Dict[str, Any]]:
    """ASIN の中古の疑いの行を ``{"ts", "price"}`` で返す。

    ``roots`` には 2 レーン (``data/price_history/`` と
    ``data/price_watch/history/``) を渡す。片方だけだと切替後の最初の観測を
    取り違えるので、価格を読む側が片方しか見ない場合でも両方渡すこと。
    """
    if not asin:
        return []
    texts = [_lane_text(r, asin) for r in roots]
    # 中古の観測が 1 行も無い ASIN (ほとんど全部) は JSON を読まずに抜ける
    if not any('"used_price"' in t for t in texts):
        return []
    return detect_suspects(_merge_lanes(*(_parse_lane(t) for t in texts)))


def split_points(points: Iterable[Dict[str, Any]],
                 suspects: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """``{"ts", "price"}`` の点列を (新品の点, 新品なしとして描く点) に分ける。

    後者は ``price_spark`` の在庫切れの点と同じ形 (``{"ts", "availability"}``)。
    """
    keys = {(s["ts"], s["price"]) for s in suspects}
    kept: List[Dict[str, Any]] = []
    oos: List[Dict[str, Any]] = []
    for pt in points:
        if (pt["ts"], pt["price"]) in keys:
            oos.append({"ts": pt["ts"], "availability": amazon_condition.NEW_UNAVAILABLE_TEXT})
        else:
            kept.append(pt)
    return kept, oos


def as_out_of_stock(suspects: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [{"ts": s["ts"], "availability": amazon_condition.NEW_UNAVAILABLE_TEXT} for s in suspects]


def suspect_datetime_keys(suspects: List[Dict[str, Any]]) -> Set[Tuple[datetime, int]]:
    """``build_price_dashboard`` の ``(datetime, price)`` の点と突き合わせる鍵。"""
    keys: Set[Tuple[datetime, int]] = set()
    for s in suspects:
        dt = parse_ts(s["ts"])
        if dt is not None:
            keys.add((dt, s["price"]))
    return keys


def needs_legacy_note(points: List[Dict[str, Any]], min_point: Dict[str, Any]) -> bool:
    """商品ページの最安値 (``min_point``) に注記が要るか。

    最安値の点が切替前で、その前 ``LOOKBACK`` の点の中央値の ``NOTE_RATIO`` 倍以下の
    ときだけ True。中古と確かめられないので消さずに、区別できていない旨を添える。
    """
    min_dt = parse_ts(min_point.get("ts"))
    if min_dt is None or min_dt >= CUTOVER:
        return False
    # 切替後に新品で同じ値段以下を観測していれば、その安値は新品でもありえた値段
    for pt in points:
        dt = parse_ts(pt.get("ts"))
        if dt is not None and dt >= CUTOVER and pt["price"] <= min_point["price"]:
            return False
    before = []
    for pt in points:
        dt = parse_ts(pt.get("ts"))
        if dt is not None and min_dt - LOOKBACK <= dt < min_dt:
            before.append(pt["price"])
    if len(before) < MEDIAN_MIN_POINTS:
        return False
    return min_point["price"] <= NOTE_RATIO * statistics.median(before)
