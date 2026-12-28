"""商品ページの「値段の動き」のグラフ (navi-brain#293 の後続・K の決定 2026-12-27)。

  - 値動きか品切れがあった品 … 自前の記録のグラフ。スイッチで Keepa の 1 年分に裏返る
  - 値段が動いていない品      … 1 文だけ (平らな線を大きく見せても分かることが無い)
  - 自前の記録が足りない品    … Keepa を前に出す (テンプレ側)

線の座標は price_spark.build_spark (品切れ・未観測の扱いの正本) のものをそのまま使い、ここでは
目盛り・印・帯・言葉を足す。図は SVG を横に引き伸ばし、文字は HTML で重ねる (スマホでも PC でも
文字の大きさが変わらないように)。位置はすべて図の幅・高さに対する % で渡す。

期間は「1か月・3か月・最大」のタブで替える (K の決定 2026-12-27)。最初に見せるのは 3 か月。
1 か月だと値段が動いていない品が 4 件に 1 件あり、最大だとスマホでは半分の品で線が詰まる。
それでも線が詰まる期間は、数日ごとにまとめて、いちばん長かった値段の線と、最安〜最高の帯で描く。
"""
from __future__ import annotations

import json
import math
import pathlib
from datetime import date, datetime, timedelta, timezone
from typing import Any

from price_spark import ARTICLE_GEOM, SEG_OUT_OF_STOCK, SEG_UNOBSERVED

_JST = timezone(timedelta(hours=9))
_X0, _XW = ARTICLE_GEOM.plot_x_min, ARTICLE_GEOM.plot_x_max - ARTICLE_GEOM.plot_x_min
_YT, _YB = ARTICLE_GEOM.plot_y_top, ARTICLE_GEOM.plot_y_bottom

# 縦の幅は少なくとも値段の 1 割にする。数十円の動きを大きな上下に見せないため
MIN_SPAN_RATIO = 0.10
_MIN_BAND = 0.8          # 1 日だけの品切れも見える帯の幅 (%)

RANGES = (("30", "1か月", 30), ("90", "3か月", 90))      # 「最大」は記録ぜんぶ
_RANGE_ROOM = 1.2        # 記録がその期間の 1.2 倍より短いなら、「最大」とほぼ同じ図になるのでタブを出さない
_PHONE_PX = 258          # スマホ (幅 375px) での図の幅
_TIGHT_PX, _TIGHT_MAX = 8, 3    # 値段の変わり目が 8px より近い所が 3 か所あれば、詰まって読めない
_GROUP_DAYS = (1, 3, 7, 14, 30)
_VIEW_W, _VIEW_H = 1000, 400    # 線の座標の細かさ。見える縦横の比は CSS が決める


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


def _every(chart: dict[str, Any]) -> list[dict[str, Any]]:
    """1 つの品の図ぜんぶ (短い期間のものと、最大のもの)。"""
    return [*chart.get("short", []), chart]


def set_out_of_stock(ph: dict[str, Any], day: str | None, today: date | None = None) -> None:
    """Amazon がいま在庫切れだと分かっているときの書き直し。

    在庫切れでも値段だけは付いている品がある。記録の上では値段が続いて見えるので、
    そのままでは買えないのに「いまが最安値」と言ってしまう。
    """
    chart = ph["chart"]
    when = f"（{md(day, today)} 確認）" if day else ""
    if chart["flat"]:
        chart["text"], chart["checked"] = f"いまは在庫切れです。最後の値段は {yen(ph['latest_price'])}でした{when}", ""
        return
    for c in _every(chart):
        if ph["out_of_stock_now"]:      # 文はもう在庫切れになっている。確かめた日だけ新しくする
            if day:
                c["tiles"][0]["when"] = f"{md(day, today)} 確認"
            continue
        c["headline"], c["tone"] = f"いまは在庫切れです。最後の値段は {yen(ph['latest_price'])}でした", "oos"
        c["tiles"][0].update(value="在庫切れ", when=when.strip("（）"))
        c["marks"] = [m for m in c["marks"] if m["kind"] != "now"]


def _headline(ph: dict[str, Any], today: date | None, name: str, lo: int, hi: int, lo_day: str,
              has_oos: bool) -> tuple[str, str]:
    """(文, 色分け)。読んだ人が「今買ってよいか」を 1 文で分かるように。``name`` は短い期間の名前 (最大は空)。"""
    low, now, days = ph["min_price"], ph["latest_price"], ph["span_days"]
    if ph["out_of_stock_now"]:
        return f"いまは在庫切れです。最後の値段は {yen(now)}（{md(ph['out_of_stock_since'], today)}）でした", "oos"
    if now <= low < ph["max_price"]:        # どの期間を見ていても、いちばん長い記録で言う
        return f"🏅 いまが、この {days} 日でいちばん安い値段です", "low"
    span = f"この {name}" if name else f"この {days} 日"
    if lo == hi:
        return (f"{span}、買えた日の値段は {yen(now)}のまま。在庫切れの日もありました" if has_oos
                else f"{span}、値段は {yen(now)}のまま動いていません"), "usual"
    if now <= lo:       # 短い期間の中だけの最安。もっと安かった日があることも言う
        return f"いまが、{span}でいちばん安い値段です。{md(ph['min_price_date'], today)} には {yen(low)}でした", "low"
    if now >= hi:
        return f"いまは、{span}でいちばん高い値段です。安い日は {yen(lo)}でした", "high"
    return f"{span + 'で' if name else ''}いちばん安かった {md(lo_day, today)} より {yen(now - lo)}高い値段です", "usual"


def _width(segment: dict[str, Any]) -> float:
    xs = [float(p.split(",")[0]) for p in segment["points"].split()]
    return xs[-1] - xs[0]


def _clip(xy: list[tuple[float, float]], x0: float) -> list[tuple[float, float]]:
    """折れ線の x0 より右だけ。"""
    if xy[0][0] >= x0:
        return xy
    for i, ((xa, ya), (xb, yb)) in enumerate(zip(xy, xy[1:])):
        if xb > x0:
            return [(x0, ya + (yb - ya) * (x0 - xa) / (xb - xa)), *xy[i + 1:]]
    return []


def _is_tight(lines: list[list[tuple[float, float]]], xw: float, height: float) -> bool:
    """スマホで、値段の変わり目が詰まって読めないか。図の高さの 1% に満たない動きは、目に見えないので数えない。"""
    turns = [xa for xy in lines for (xa, ya), (xb, yb) in zip(xy, xy[1:]) if abs(ya - yb) > height * 0.01]
    return sum((b - a) / xw * _PHONE_PX < _TIGHT_PX for a, b in zip(turns, turns[1:])) >= _TIGHT_MAX


def _group(xy: list[tuple[float, float]], end: float, unit: float) -> tuple[list, list]:
    """階段の線を右端から unit ごとにまとめる。(いちばん長く続いた値段の線, 最安〜最高の帯)。"""
    runs = [(xa, xb, ya) for (xa, ya), (xb, _) in zip(xy, xy[1:]) if xb > xa]
    line, upper, lower = [], [], []
    a = xy[0][0]
    # 幅の無い一瞬の値段 (丸めで同じ位置に重なった上下)。線には出ないが、帯には入れる
    spikes = [(x, y) for (xa, _), (x, y), (xb, _) in zip(xy, xy[1:], xy[2:]) if xa == x == xb]
    while a < xy[-1][0] - 1e-6:
        b = min(end - unit * (math.ceil((end - a) / unit - 1e-6) - 1), xy[-1][0])
        held: dict[float, float] = {}
        for ra, rb, y in runs:
            if min(rb, b) > max(ra, a):
                held[y] = held.get(y, 0) + min(rb, b) - max(ra, a)
        ys = [*held, *(y for x, y in spikes if a < x <= b)]
        y = max(held, key=held.get)
        line += [(a, y), (b, y)]
        upper += [(a, min(ys)), (b, min(ys))]
        lower += [(a, max(ys)), (b, max(ys))]
        a = b
    if line and line[-1][1] != xy[-1][1]:       # 右端は、最後の値段で終える
        line.append(xy[-1])
    return line, upper + lower[::-1]


def build(ph: dict[str, Any], start: datetime, end: datetime, today: date | None = None) -> dict[str, Any]:
    """``ph`` は build_post._attach_price_history の price_history (spark を含む)。

    返すのは「最大」の図。短い期間の図は ``short`` に、最初に見せる期間は ``first`` に入れる。
    """
    # 図に幅が出ないほど短い在庫切れ (さっき切れたばかり) だけなら、図にせず 1 文で言う
    has_oos = any(s["state"] == SEG_OUT_OF_STOCK and _width(s) >= 0.1 for s in ph["spark"]["segments"])
    if ph["min_price"] == ph["max_price"] and not has_oos:
        checked = ph.get("last_checked_date") or ph["points"][-1]["date"]
        return {"flat": True, "checked": md(checked, today),
                "text": f"この {ph['span_days']} 日、Amazon の値段は {yen(ph['latest_price'])}のまま動いていません"}
    total = (end - start).total_seconds() / 86400
    short = [_view(ph, end - timedelta(days=days), end, days / total, today, key, name)
             for key, name, days in RANGES if total >= days * _RANGE_ROOM]
    short = [c for c in short if c]
    first = next((c["key"] for c in short if c["key"] == "90" and c["moved"]), "max")
    return {**_view(ph, start, end, 1, today, "max", "最大"), "short": short, "first": first}


def _view(ph: dict[str, Any], start: datetime, end: datetime, share: float, today: date | None,
          key: str, name: str) -> dict[str, Any] | None:
    """記録の右側 ``share`` の分だけの図。その期間に値段の記録が無ければ None (ずっと在庫切れ)。"""
    spark, now = ph["spark"], ph["latest_price"]
    xw = _XW * share
    x0 = _X0 + _XW - xw
    segments = [(s["state"], _clip([tuple(map(float, p.split(","))) for p in s["points"].split()], x0))
                for s in spark["segments"]]
    segments = [(state, xy) for state, xy in segments if xy]
    drawn = [(state, xy) for state, xy in segments if state != SEG_OUT_OF_STOCK]
    has_oos = len(drawn) < len(segments)

    # (横の位置, 値段, 日付)。期間の左端では、その前から続いている値段を見る
    pts = [(d["x"], p["price"], p["date"]) for d, p in zip(spark["dots"], ph["points"])]
    seen = [p for p in pts if p[0] >= x0]
    before = [p for p in pts if p[0] < x0]
    if before and drawn:
        first = drawn[0][1]
        if first[0][0] <= x0 + 1e-6:
            seen.insert(0, (x0, before[-1][1], start.astimezone(_JST).date().isoformat()))
        else:       # 期間の始めは在庫切れ。期間より前の値段から伸びる縦の線は描かない
            while len(first) > 1 and first[1][0] == first[0][0]:
                del first[0]
    if not seen or not drawn:
        return None
    lo, hi = min(p[1] for p in seen), max(p[1] for p in seen)
    low, high = next(p for p in seen if p[1] == lo), next(p for p in seen if p[1] == hi)

    span = max(hi - lo, hi * MIN_SPAN_RATIO)
    mid = (hi + lo) / 2
    step = _step(span)
    bottom = max(0, math.floor((mid - span / 2) / step) * step)
    top = math.ceil((mid + span / 2) / step) * step

    def svg_y(price: float) -> float:
        # build_spark の縦の決まり: 最安が _YB、最高が _YT、動きが無ければまん中
        a, b = ph["min_price"], ph["max_price"]
        if a == b:
            return (_YT + _YB) / 2 - (price - a) / span * (_YB - _YT)
        return _YT + (1 - (price - a) / (b - a)) * (_YB - _YT)

    y0, y1 = svg_y(top), svg_y(bottom)

    def pts(xy: list[tuple[float, float]]) -> str:
        return " ".join(f"{round((x - x0) / xw * _VIEW_W)},{round((y - y0) / (y1 - y0) * _VIEW_H)}" for x, y in xy)

    def left(x: float) -> float:
        return round((x - x0) / xw * 100, 1)

    def top_of(price: float) -> float:
        return round((top - price) / (top - bottom) * 100, 1)

    grouped = 0
    if _is_tight([xy for state, xy in drawn if state != SEG_UNOBSERVED], xw, y1 - y0):
        days = (end - start).total_seconds() / 86400
        grouped = next((d for d in _GROUP_DAYS if d / days * _PHONE_PX >= _TIGHT_PX), _GROUP_DAYS[-1])
        unit = grouped / days * xw
    lines, areas, bands = [], [], []
    for state, xy in segments:
        if state == SEG_OUT_OF_STOCK:
            a, b = left(xy[0][0]), left(xy[-1][0])
            w = max(b - a, _MIN_BAND)
            bands.append({"left": round(min(a, 100 - w), 1), "width": round(w, 1)})
        elif grouped and state != SEG_UNOBSERVED and xy[-1][0] - xy[0][0] > 0.05:
            line, band = _group(xy, x0 + xw, unit)
            lines.append({"points": pts(line), "gap": False})
            areas.append(pts(band))
        else:
            lines.append({"points": pts(xy), "gap": state == SEG_UNOBSERVED})
            if not grouped:
                areas.append(pts([*xy, (xy[-1][0], y1), (xy[0][0], y1)]))

    def mark(kind: str, label: str, x: float, price: int) -> dict[str, Any]:
        # 名前は線と重ならない側へ (安い日は下、高い日は上)。下に余白が無いときは上
        y = top_of(price)
        return {"kind": kind, "name": label, "left": left(x), "top": y, "under": kind == "low" and y < 88}

    marks = []
    if lo != hi:
        marks.append(mark("low", "最安", low[0], lo))
        if now != hi:       # いまが最高値なら、印は「いま」だけにする
            marks.append(mark("high", "最高", high[0], hi))
    if not ph["out_of_stock_now"]:
        # 線は最後に確かめた日まで伸びているので、「いま」の印は線の右端に置く
        marks.append(mark("now", "いま", drawn[-1][1][-1][0], now))

    text, tone = _headline(ph, today, "" if key == "max" else name, lo, hi, low[2], has_oos)
    checked = ph["out_of_stock_checked_date"] if ph["out_of_stock_now"] \
        else ph.get("last_checked_date") or ph["points"][-1]["date"]
    tiles = [{"kind": "now", "name": "いま", "value": "在庫切れ" if ph["out_of_stock_now"] else yen(now),
              "when": f"{md(checked, today)} 確認"}]
    if lo != hi:
        tiles += [{"kind": "low", "name": "最安値", "value": yen(lo), "when": md(low[2], today)},
                  {"kind": "high", "name": "最高値", "value": yen(hi), "when": md(high[2], today)}]
    return {
        "flat": False, "key": key, "name": name, "headline": text, "tone": tone, "tiles": tiles,
        "moved": lo != hi or has_oos, "grouped": grouped,
        "view": f"0 0 {_VIEW_W} {_VIEW_H}",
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
    for c in _every(chart):
        bottom, top = c["range"]
        if bottom < usual < top:
            c["usual"] = {"top": round((top - usual) / (top - bottom) * 100, 1), "text": f"ふだん {yen(usual)}"}


# ---- 一覧のカードに出す小さい図 (partials/price_spark_for.html) ----

_CARD_W, _CARD_H = 300, 100
CARD_FLAT_DAYS = 30     # 「ずっと同じ値段」と言える、記録のいちばん短い長さ


def _card_path(points: str, close: bool = False, base: bool = False) -> str:
    """``x,y x,y …`` (1000×400) を 300×100 の path にする。階段の線なので H / V だけで短く書ける。

    ``base`` は線の下を図の底まで塗る形、``close`` はもう閉じた形 (帯) のとき。
    """
    pts: list[tuple[int, int]] = []
    for p in points.split():
        a, b = p.split(",")
        x, y = round(int(a) * _CARD_W / _VIEW_W), round(int(b) * _CARD_H / _VIEW_H)
        if len(pts) > 1:        # 同じ向きに続く点は、最後の 1 つだけ残す
            (ax, ay), (bx, by) = pts[-2:]
            if ay == by == y and (bx - ax) * (x - bx) >= 0 or ax == bx == x and (by - ay) * (y - by) >= 0:
                pts.pop()
        if not pts or pts[-1] != (x, y):
            pts.append((x, y))
    x0, y0 = px, py = pts[0]
    out = [f"M{x0} {y0}"]
    for x, y in pts[1:]:
        out.append(f"H{x}" if y == py else f"V{y}" if x == px else f"L{x} {y}")
        px, py = x, y
    if base:
        out.append(f"V{_CARD_H}H{x0}Z")
    elif close:
        out.append("Z")
    return "".join(out)


def card(ph: dict[str, Any] | None, today: date | None = None) -> dict[str, Any] | None:
    """商品ページで最初に見える図を、カードの大きさに減らしたもの。出すものが無ければ None。

    値段が動いていない商品は図にせず (横棒 1 本になる)、``flat`` に 1 行の文を入れる。
    ``set_out_of_stock`` の後に呼ぶ (在庫切れの商品に「いま最安」と出さないため)。
    """
    chart = (ph or {}).get("chart")
    if not chart:
        return None
    if chart["flat"]:
        if ph["span_days"] < CARD_FLAT_DAYS or ph["out_of_stock_now"] or "在庫切れ" in chart["text"]:
            return None
        return {"flat": f"この {ph['span_days']} 日ずっと", "price": f"¥{ph['latest_price']:,}"}
    c = next((s for s in _every(chart) if s["key"] == chart["first"]), chart)
    tiles = {t["kind"]: t for t in c["tiles"]}
    if "low" not in tiles:      # 在庫が切れただけで、値段は動いていない
        return None
    now = ph["latest_price"]
    sold_out = tiles["now"]["value"] == "在庫切れ"
    lo, hi = (int("".join(ch for ch in tiles[k]["value"] if ch.isdigit())) for k in ("low", "high"))

    rows = [("high", "最高", hi), ("low", "最安", lo)]
    if not sold_out:
        # いまの値段が最高・最安と同じなら、1 行にまとめる
        rows = [r for r in rows if r[2] != now] + [("now", "いま", now)]
    rows.sort(key=lambda r: -r[2])
    prices = [{"kind": k, "name": n, "value": f"¥{v:,}"} for k, n, v in rows]

    chip = None
    if sold_out:
        chip = {"kind": "oos", "text": "在庫切れ"}
    elif now <= ph["min_price"]:
        chip = {"kind": "low", "text": "🏅 いま最安"}
    elif now <= lo:
        chip = {"kind": "low", "text": f"{c['name']}で最安"}

    solid = [ln["points"] for ln in c["lines"] if not ln["gap"]]
    gaps = [ln["points"] for ln in c["lines"] if ln["gap"]]
    wide = [ln["points"] for ln in c["lines"] if len({p.split(",")[0] for p in ln["points"].split()}) > 1]
    shown = {r[0] for r in rows}
    return {
        "from": md(c["from"], today), "to": md(c["to"], today),
        "line": "".join(map(_card_path, solid)),
        "gap": "".join(map(_card_path, gaps)),
        "area": "".join(_card_path(p, base=True) for p in wide),
        "band": "".join(_card_path(p, close=True) for p in c["areas"]) if c["grouped"] else "",
        "oos": [[b["left"], b["width"]] for b in c["bands"]],
        "dots": [{"kind": m["kind"], "left": m["left"], "top": m["top"]} for m in c["marks"] if m["kind"] in shown],
        "prices": prices, "chip": chip,
    }


def write_cards(cards: dict[str, dict[str, Any]], path: pathlib.Path) -> pathlib.Path:
    """``hugo/data/price_sparks.json``。キーは大文字の ASIN。図の無い商品はキーごと入れない。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"sparks": cards}, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    return path
