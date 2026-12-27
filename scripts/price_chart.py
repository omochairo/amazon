"""商品ページの「値段の動き」のグラフ (navi-brain#293 の後続・K の決定 2026-12-27)。

  - 値動きか品切れがあった品 … 自前の記録のグラフ。スイッチで Keepa の 1 年分に裏返る
  - 値段が動いていない品      … 1 文だけ (平らな線を大きく見せても分かることが無い)
  - 自前の記録が足りない品    … Keepa を前に出す (テンプレ側)

線の座標は price_spark.build_spark (品切れ・未観測の扱いの正本) のものをそのまま使い、ここでは
目盛り・印・帯・言葉を足す。図は SVG を横に引き伸ばし、文字は HTML で重ねる (スマホでも PC でも
文字の大きさが変わらないように)。位置はすべて図の幅・高さに対する % で渡す。
"""
from __future__ import annotations

import math
from datetime import date, datetime, timedelta, timezone
from typing import Any

from price_spark import ARTICLE_GEOM, SEG_OUT_OF_STOCK, SEG_UNOBSERVED

_JST = timezone(timedelta(hours=9))
_X0, _XW = ARTICLE_GEOM.plot_x_min, ARTICLE_GEOM.plot_x_max - ARTICLE_GEOM.plot_x_min
_YT, _YB = ARTICLE_GEOM.plot_y_top, ARTICLE_GEOM.plot_y_bottom

# 縦の幅は少なくとも値段の 1 割にする。数十円の動きを大きな上下に見せないため
MIN_SPAN_RATIO = 0.10
_MIN_BAND = 0.8          # 1 日だけの品切れも見える帯の幅 (%)


def md(day: str | None, today: date | None = None) -> str:
    """``YYYY-MM-DD`` → ``12/27``。10 か月より前は年も付ける (去年の同じ日と読み違えるため)。"""
    if not day:
        return ""
    d = date.fromisoformat(day[:10])
    today = today or datetime.now(_JST).date()
    return f"{d.year}/{d.month}/{d.day}" if (today - d).days > 300 else f"{d.month}/{d.day}"


def yen(n: int) -> str:
    return f"{n:,} 円"


def _step(span: float) -> int:
    """目盛りの間隔。3〜5 本になる切りのよい数 (1・2・5 × 10 のべき)。"""
    raw = max(span / 4, 1)
    mag = 10 ** math.floor(math.log10(raw))
    return int(next(m * mag for m in (1, 2, 5, 10) if m * mag >= raw))


def _x_ticks(start: datetime, end: datetime) -> list[dict[str, Any]]:
    """月の頭に「10月」。期間が短いときは 1 週間ごとに「12/8」。"""
    a, b = start.astimezone(_JST), end.astimezone(_JST)
    total = (b - a).total_seconds()
    if total <= 0:
        return []
    ticks: list[tuple[datetime, str]] = []
    if (b - a).days >= 60:
        y, m = (a.year, a.month + 1) if a.month < 12 else (a.year + 1, 1)
        while (t := datetime(y, m, 1, tzinfo=_JST)) <= b:
            ticks.append((t, f"{m}月"))
            y, m = (y, m + 1) if m < 12 else (y + 1, 1)
        every = math.ceil(len(ticks) / 7)       # 1 年を超えても 7 個まで
        ticks = ticks[::every]
    else:
        t = datetime(a.year, a.month, a.day, tzinfo=_JST) + timedelta(days=7)
        while t <= b:
            ticks.append((t, f"{t.month}/{t.day}"))
            t += timedelta(days=7 if (b - a).days < 45 else 14)
    out = [{"left": round((t - a).total_seconds() / total * 100, 1), "text": s} for t, s in ticks]
    return [t for t in out if 3 <= t["left"] <= 97]


def set_out_of_stock(ph: dict[str, Any], day: str | None, today: date | None = None) -> None:
    """Amazon がいま在庫切れだと分かっているときの書き直し。

    在庫切れでも値段だけは付いている品がある。記録の上では値段が続いて見えるので、
    そのままでは買えないのに「いまが最安値」と言ってしまう。
    """
    chart = ph["chart"]
    if ph["out_of_stock_now"] and not chart["flat"]:    # 文はもう在庫切れになっている。確かめた日だけ新しくする
        if day:
            chart["tiles"][0]["when"] = f"{md(day, today)} 確認"
        return
    when = f"（{md(day, today)} 確認）" if day else ""
    if chart["flat"]:
        chart["text"], chart["checked"] = f"いまは在庫切れです。最後の値段は {yen(ph['latest_price'])}でした{when}", ""
        return
    chart["headline"], chart["tone"] = f"いまは在庫切れです。最後の値段は {yen(ph['latest_price'])}でした", "oos"
    chart["tiles"][0].update(value="在庫切れ", when=when.strip("（）"))
    chart["marks"] = [m for m in chart["marks"] if m["kind"] != "now"]


def _headline(ph: dict[str, Any], today: date | None) -> tuple[str, str]:
    """(文, 色分け)。読んだ人が「今買ってよいか」を 1 文で分かるように。"""
    lo, hi, now, days = ph["min_price"], ph["max_price"], ph["latest_price"], ph["span_days"]
    if ph["out_of_stock_now"]:
        return f"いまは在庫切れです。最後の値段は {yen(now)}（{md(ph['out_of_stock_since'], today)}）でした", "oos"
    if lo == hi:
        return f"この {days} 日、値段は {yen(now)}のまま。途中で在庫切れがありました", "usual"
    if now <= lo:
        return f"🏅 いまが、この {days} 日でいちばん安い値段です", "low"
    if now >= hi:
        return f"いまは、この {days} 日でいちばん高い値段です。安い日は {yen(lo)}でした", "high"
    return f"いちばん安かった {md(ph['min_price_date'], today)} より {yen(now - lo)}高い値段です", "usual"


def build(ph: dict[str, Any], start: datetime, end: datetime, today: date | None = None) -> dict[str, Any]:
    """``ph`` は build_post._attach_price_history の price_history (spark を含む)。"""
    spark, lo, hi, now = ph["spark"], ph["min_price"], ph["max_price"], ph["latest_price"]
    has_oos = any(s["state"] == SEG_OUT_OF_STOCK for s in spark["segments"])
    checked = ph.get("last_checked_date") or ph["points"][-1]["date"]
    if lo == hi and not has_oos:
        return {"flat": True, "text": f"この {ph['span_days']} 日、Amazon の値段は {yen(now)}のまま動いていません",
                "checked": md(checked, today)}

    span = max(hi - lo, hi * MIN_SPAN_RATIO)
    mid = (hi + lo) / 2
    step = _step(span)
    bottom = max(0, math.floor((mid - span / 2) / step) * step)
    top = math.ceil((mid + span / 2) / step) * step

    def svg_y(price: float) -> float:
        # build_spark の縦の決まり: 最安が _YB、最高が _YT、動きが無ければまん中
        if hi == lo:
            return (_YT + _YB) / 2 - (price - lo) / span * (_YB - _YT)
        return _YT + (1 - (price - lo) / (hi - lo)) * (_YB - _YT)

    y0, y1 = svg_y(top), svg_y(bottom)

    def left(x: float) -> float:
        return round((x - _X0) / _XW * 100, 1)

    def top_of(price: float) -> float:
        return round((top - price) / (top - bottom) * 100, 1)

    lines, areas, bands = [], [], []
    for seg in spark["segments"]:
        xy = [tuple(map(float, p.split(","))) for p in seg["points"].split()]
        if seg["state"] == SEG_OUT_OF_STOCK:
            a, b = left(xy[0][0]), left(xy[-1][0])
            w = max(b - a, _MIN_BAND)
            bands.append({"left": round(min(a, 100 - w), 1), "width": round(w, 1)})
            continue
        lines.append({"points": seg["points"], "gap": seg["state"] == SEG_UNOBSERVED})
        areas.append(f"{seg['points']} {xy[-1][0]:g},{y1:.1f} {xy[0][0]:g},{y1:.1f}")

    dots = spark["dots"]
    prices = [p["price"] for p in ph["points"]]

    def mark(kind: str, i: int) -> dict[str, Any]:
        # 名前は線と重ならない側へ (安い日は下、高い日は上)。下に余白が無いときは上
        y = top_of(prices[i])
        return {"kind": kind, "name": {"low": "最安", "high": "最高"}[kind], "left": left(dots[i]["x"]), "top": y,
                "under": kind == "low" and y < 88}

    marks = []
    if lo != hi:
        marks.append(mark("low", prices.index(lo)))
        if now != hi:       # いまが最高値なら、印は「いま」だけにする
            marks.append(mark("high", prices.index(hi)))
    if not ph["out_of_stock_now"]:
        # 線は最後に確かめた日まで伸びているので、「いま」の印は線の右端に置く
        last = next(s for s in reversed(spark["segments"]) if s["state"] != SEG_OUT_OF_STOCK)
        marks.append({"kind": "now", "name": "いま", "under": False, "left": left(float(last["points"].split()[-1].split(",")[0])), "top": top_of(now)})

    text, tone = _headline(ph, today)
    tiles = [{"kind": "now", "name": "いま", "value": "在庫切れ" if ph["out_of_stock_now"] else yen(now),
              "when": f"{md(ph['out_of_stock_checked_date'] if ph['out_of_stock_now'] else checked, today)} 確認"}]
    if lo != hi:
        max_date = next(p["date"] for p in ph["points"] if p["price"] == hi)
        tiles += [{"kind": "low", "name": "最安値", "value": yen(lo), "when": md(ph["min_price_date"], today)},
                  {"kind": "high", "name": "最高値", "value": yen(hi), "when": md(max_date, today)}]
    return {
        "flat": False, "headline": text, "tone": tone, "tiles": tiles,
        "view": f"{_X0:g} {y0:.1f} {_XW:g} {y1 - y0:.1f}",
        "lines": lines, "areas": areas, "bands": bands, "marks": marks,
        "has_gap": any(ln["gap"] for ln in lines),
        "y": [{"top": top_of(v), "text": f"{v:,}"} for v in range(bottom, top + 1, step)],
        "x": _x_ticks(start, end),
        "from": start.astimezone(_JST).strftime("%Y-%m-%dT%H:%M"),
        "to": end.astimezone(_JST).strftime("%Y-%m-%dT%H:%M"),
        "range": [bottom, top],
    }


def add_usual(chart: dict[str, Any] | None, usual: int | None) -> None:
    """冒頭の買い時の目盛りと同じ「ふだんの価格」の線を足す。図の外に出る値は足さない。"""
    if not chart or chart["flat"] or not usual:
        return
    bottom, top = chart["range"]
    if bottom < usual < top:
        chart["usual"] = {"top": round((top - usual) / (top - bottom) * 100, 1), "text": f"ふだん {yen(usual)}"}

