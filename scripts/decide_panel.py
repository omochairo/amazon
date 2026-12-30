"""商品ページの冒頭の箱に出す図の中身を作る (navi-brain#293 案3)。

K の決定 (2026-12-27): 文章を減らし、読者が選ぶための情報を図で見せる。

  gauge  買い時の目盛り。いまの Amazon の値段が、この 90 日の「ふだんの価格」より安いか高いか
  axes   分析結果。4 軸の小さいレーダーと 5 つの丸、低いときはその理由
  fit    わが家に合う？ 種類ごとに替える目安 (人数・時間・ピース数・大きさ・電池など)。**点には入れない**
  lead   3 つの組 (fit_groups.py) だけ、目安の上に出す問いと答え (これだけで遊べる？ など)
  book   紙の絵本は点を付けないので、4 つの帯 (年齢・1 回の長さ・楽しみ方・読まれてきた年数)

ここは表示だけで、点は変えない。分からない項目は出さない (「不明」と書かない)。
文は決まった形だけで、AI には書かせない。見た目は templates/decide_panel.j2 と custom.css。
"""
from __future__ import annotations

import math
import pathlib
import re
import statistics
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

import build_price_dashboard as dash
import fit_groups
import maker_evidence
import play_facts
import score_calculator as sc

_JST = timezone(timedelta(hours=9))

# ---------------------------------------------------------------- 買い時の目盛り

GAUGE_MIN_POINTS = 3       # 観測が 3 回未満・30 日未満の品は「ふだん」が言えないので出さない
GAUGE_MIN_SPAN_DAYS = 30
GAUGE_STALE_DAYS = 14      # 値段を取った日が古い品も出さない
_GAUGE_EDGE = 0.30         # 目盛りの端 = ふだんの ±30%

ZONES = {"low": "いつもより安い", "usual": "いつもの値段", "high": "いつもより高い"}
ZONE_FACES = {"low": "😍", "usual": "🙂", "high": "🤔"}      # 目盛りの目印


def price_gauge(points: list[tuple[datetime, int]], price: int, checked_on: str | None,
                now: datetime | None = None) -> dict[str, Any] | None:
    """``points`` は値下げ一覧 (/price/) と同じ観測の列 (build_price_dashboard.load_merged_history)。

    「ふだんの価格」と「安い・高い」の境目も値下げ一覧と同じ定義を使う (ページで話が食い違わないように)。"""
    now = now or datetime.now(timezone.utc)
    try:
        seen = datetime.fromisoformat(f"{checked_on}T12:00:00+09:00")
    except ValueError:
        return None
    if price <= 0 or now - seen > timedelta(days=GAUGE_STALE_DAYS):
        return None
    start = now - timedelta(days=dash._WINDOW_DAYS)
    window = [(t, p) for t, p in points if start <= t <= now]
    if len(window) < GAUGE_MIN_POINTS or (now - window[0][0]).days < GAUGE_MIN_SPAN_DAYS:
        return None
    usual = dash.usual_price(dash.carried_window(points, start, now), start, now)
    if usual is None:
        return None
    ref = usual[0]
    diff = price - ref
    zone = "usual"
    if abs(diff) >= dash._DROP_YEN_THRESHOLD and abs(diff) / ref >= dash._DROP_PCT_THRESHOLD:
        zone = "low" if diff < 0 else "high"
    ratio = max(-_GAUGE_EDGE, min(_GAUGE_EDGE, diff / ref))
    return {"price": price, "usual": ref, "zone": zone, "word": ZONES[zone], "face": ZONE_FACES[zone],
            "diff": abs(diff), "pos": round(50 + ratio / _GAUGE_EDGE * 46, 1), "checked_on": checked_on}


# ---------------------------------------------------------------- 分析結果

_RADAR = 122
_R = _RADAR / 2 - 15
_DIRS = ((0, -1), (1, 0), (0, 1), (-1, 0))      # AXES の順に 上・右・下・左


def _points(values: Iterable[float], r: float = _R) -> str:
    c = _RADAR / 2
    return " ".join(f"{c + dx * r * v / 5:.1f},{c + dy * r * v / 5:.1f}" for (dx, dy), v in zip(_DIRS, values))


def _axis_note(key: str, bd: dict[str, int], labels: dict[str, Any]) -> str:
    """軸の横に出す短い言葉。書かれていないときは空 (「記載なし」と出す)。"""
    if key == "maker":
        if bd["maker_level"] == 3:
            return "実績の厚いメーカー" if bd["proven"] else "メーカーを確認ずみ"
        return "会社は分かる" if bd["maker_level"] == 2 else "会社を確かめられない"
    if key == "learn":
        return "・".join((labels.get("edu") or [])[:3])
    if key == "variety":
        return "・".join(w for w, on in (("別の遊びも", bd["split"]), ("毎回変わる", bd["vary"])) if on)
    if bd["end"]:      # 段階の記載があっても、点は「使い切り」の側で決まる
        return "飾る・使い切りが中心"
    return "難しさ・年齢の段階あり" if bd["step"] else "くり返し遊べる"


def usual_by_kind(results: Iterable[tuple[str, dict[str, int]]]) -> dict[str, dict[str, Any]]:
    """種類ごとの「ふつう」= 裏付けのある本体の中央値。レーダーの点線と、低い理由を出す境目に使う。"""
    rows: dict[str, list[tuple[dict[str, int], int]]] = {}
    for kind, bd in results:
        if sc.is_trusted(bd):
            rows.setdefault(kind, []).append((sc.compute_ivs_axes(bd), sc.total(bd)))
    return {k: {"axes": {key: round(statistics.median(a[key] for a, _ in v)) for key, _, _ in sc.AXES},
                "total": round(statistics.median(t for _, t in v))}
            for k, v in rows.items() if len(v) >= 20}


LOW_STEPS = 2      # ふつうより 2 段 (8 点) 以上低い品にだけ理由を出す


def score_panel(sr: sc.ScoreResult, usual: dict[str, Any] | None) -> dict[str, Any]:
    axes = sc.compute_ivs_axes(sr.breakdown)
    rows = []
    for key, icon, label in sc.AXES:
        note = _axis_note(key, sr.breakdown, sr.labels)
        rows.append({"key": key, "icon": icon, "label": label, "value": axes[key], "note": note})
    c = _RADAR / 2
    values = [r["value"] for r in rows]
    out = {
        "size": _RADAR, "center": c, "lo": round(c - _R, 1), "hi": round(c + _R, 1),
        "rows": rows,
        "shape": _points(values),
        # 走査線: 中心から真上までの線と、その後ろ 50 度の扇
        "sweep": f"M{c:g} {c:g}V{c - _R:g}A{_R:g} {_R:g} 0 0 0 {c - _R * math.sin(math.radians(50)):.1f} "
                 f"{c - _R * math.cos(math.radians(50)):.1f}Z",
        "grid": [_points([k] * 4) for k in (1, 2, 3, 4, 5)],
        "dots": [{"x": round(c + dx * _R * r["value"] / 5, 1), "y": round(c + dy * _R * r["value"] / 5, 1),
                  "known": bool(r["note"])} for (dx, dy), r in zip(_DIRS, rows)],
        "marks": [{"x": round(c + dx * (_R + 9), 1), "y": round(c + dy * (_R + 9) + 4.5, 1), "icon": r["icon"]}
                  for (dx, dy), r in zip(_DIRS, rows)],
        "usual": _points([usual["axes"][k] for k, _, _ in sc.AXES]) if usual else None,
        "low_reason": sc.low_reason(sr, usual["total"] - LOW_STEPS * sc.STEP_POINTS + 1) if usual
        else sc.low_reason(sr, 0),
    }
    return out


# ---------------------------------------------------------------- わが家に合う？

FIT_MIN = 2      # 対象年齢だけなら、すぐ下の「こんな方へ」と同じなので欄ごと出さない


def _nums(s: Any) -> list[float]:
    return [float(x) for x in re.findall(r"\d+(?:\.\d+)?", str(s or ""))]


def _tile(icon: str, name: str, value: str, sub: str = "") -> dict[str, str]:
    return {"icon": icon, "name": name, "value": value, "sub": sub}


def age_tile(months: int | None, estimate: bool = False) -> dict[str, str] | None:
    """``estimate`` はメーカーの表記が見つかっていない年齢 (age_semantics.age_is_estimate)。言い切らない。"""
    if months is None:
        return None
    years, rest = divmod(months, 12)
    if months == 0 or (months < 24 and rest):
        text = f"{months} か月〜"
    else:
        text = f"{years} 歳{'半' if rest == 6 else f' {rest} か月' if rest else ''}〜"
    return _tile("🎂", "年齢の目安" if estimate else "対象年齢", text)


def people_range(s: Any) -> tuple[int, int] | None:
    """「2-4」「2〜4」「2人以上」「最大12」「何人でも」を (少ない方, 多い方) にそろえる。上限なしは 0。"""
    s = str(s or "")
    if s == "何人でも":
        return 2, 0
    d = [int(x) for x in re.findall(r"\d+", s)]
    if not d or max(d) > 20 or min(d) < 1:      # 「24」のような書き損じは使わない
        return None
    if len(d) == 1:
        if re.search(r"以上|[-〜～~]$", s):
            return d[0], 0
        if "最大" in s or "まで" in s:
            return (2, d[0]) if d[0] > 2 else None
        return None if re.search(r"数|複数", s) else (d[0], d[0])
    return min(d[:2]), max(d[:2])


def _people_text(r: tuple[int, int]) -> str:
    lo, hi = r
    return f"{lo} 人〜" if not hi else f"{lo} 人" if lo == hi else f"{lo}〜{hi} 人"


_BATTERY_NONE = re.compile(r"電池\s*[:：・]?\s*(不要|不使用|使用しません|は使用しません|は不要|を?使わない|いらず|なし)|電源不要")
_BATTERY_KIND = re.compile(r"(単\s*[1-5一二三四五]|LR\s?\d+|CR\s?\d+|ボタン)[^、。/／]{0,8}?電?池?[^、。/／0-9]{0,8}?(\d{1,2})\s*(本|個)"
                           r"|(単\s*[1-5一二三四五]|LR\s?\d+|CR\s?\d+)\s*[^、。/／0-9]{0,6}?[×xX*]\s*(\d{1,2})")
_BATTERY_SOLD = re.compile(r"電池[^、。/／]{0,24}(別売|別途)|\(?別売り?\)?[^、。/／]{0,4}電池|本\s*[（(]?別売")
_CHARGE = re.compile(r"(USB[^、。/／]{0,10}充電|充電式(?!電池)|充電池内蔵|Type-?C[^、。/／]{0,6}充電)")
_KANJI = str.maketrans("一二三四五", "12345")


def battery_tile(texts: list[str]) -> dict[str, str] | None:
    j = unicodedata.normalize("NFKC", " / ".join(texts))      # 「単４電池１１個」も読む
    none, kind, charge = _BATTERY_NONE.search(j), _BATTERY_KIND.search(j), _CHARGE.search(j)
    if sum(map(bool, (none, kind))) == 2:      # 書いてあることが食い違う品には出さない
        return None
    if kind:
        name = re.sub(r"\s", "", kind[1] or kind[4]).translate(_KANJI)
        n = kind[2] or kind[5]
        return _tile("🔋", "電池", f"{name} × {n}", "別売り" if _BATTERY_SOLD.search(j) else "")
    if charge:
        return _tile("🔌", "電源", "充電式")
    return _tile("🔋", "電池", "いらない") if none else None


_NUM = r"(\d+(?:\.\d+)?)"
_BODY_SIZE = re.compile(r"(?:本体|商品|製品|完成|組み立て時|組立時|使用時)(?:の)?(?:サイズ|寸法|大きさ)[^0-9A-Za-z]{0,8}(.{4,60})")
_SIZE3 = re.compile(rf"[^0-9]{{0,8}}{_NUM}\s*(mm|cm|㎝|㎜|ｃｍ|ｍｍ)?[^0-9]{{1,8}}{_NUM}\s*(mm|cm|㎝|㎜|ｃｍ|ｍｍ)?[^0-9]{{1,8}}{_NUM}\s*(mm|cm|㎝|㎜|ｃｍ|ｍｍ)")
_PACKAGE = re.compile(r"(梱包|パッケージ|外箱|箱の?|包装)(サイズ|寸法|の?大きさ)")
_UNIT_MM = {"mm": 0.1, "㎜": 0.1, "ｍｍ": 0.1}


def size_tile(texts: list[str], specs: dict[str, Any]) -> dict[str, str] | None:
    """縦横高さの 3 つがそろう品だけ。本体の大きさの書き方を優先し、箱の大きさしか書いていない品には出さない。"""
    dims: list[float] | None = None
    for t in texts:
        m = _BODY_SIZE.search(t)
        s = _SIZE3.match(m[1]) if m else None
        if s:
            # 単位の無い辺は、後ろの辺の単位で読む (「22.5cm×22.5cm 厚さ33mm」は辺ごとに違う)
            u3 = s[6]
            u2 = s[4] or u3
            u1 = s[2] or u2
            dims = [float(n) * _UNIT_MM.get(u, 1.0) for n, u in ((s[1], u1), (s[3], u2), (s[5], u3))]
            break
    if dims is None and not _PACKAGE.search(" / ".join(texts)):
        d = specs.get("dimensions") if isinstance(specs.get("dimensions"), dict) else {}
        got = [re.fullmatch(rf"\s*{_NUM}\s*(mm|cm)\s*", str(d.get(k) or "")) for k in ("width", "depth", "height")]
        if all(got):
            dims = [float(m[1]) * _UNIT_MM.get(m[2], 1.0) for m in got]
    if not dims or min(dims) < 0.3 or max(dims) > 400 or max(dims) < 2:
        return None
    return _tile("📏", "大きさ", "約 " + "×".join(f"{round(x) if x >= 10 else round(x, 1):g}" for x in dims) + " cm")


# ---------------------------------------------------------------- 3 つの組の問いと答え (fit_groups.py)

_MATERIAL = (("シリコーン", r"シリコ"), ("ポリウレタン", r"ウレタン|(?<![A-Za-z])PU(?![A-Za-z])"), ("TPR", r"TPR"), ("TPE", r"TPE"), ("EVA", r"EVA"),
             ("ゴム", r"ゴム|ラバー"), ("布", r"布|ポリエステル|綿"), ("プラスチック", r"プラスチック|ABS"))


def fit_lead(group: str, fit: dict[str, Any], needs_body: bool) -> dict[str, Any] | None:
    """その組の問いと答え。分からなければ None (目安だけにする)。

    tone = need (別に要る物がある) / ok (これだけで遊べる) / info、chips = [(目印, 言葉)]"""
    if group == "link":
        ask, need = "これだけで遊べる？", list(fit.get("need") or []) or (["本体"] if needs_body else [])
        if need:
            return {"group": group, "ask": ask, "tone": "need", "answer": "別に要る物があります", "sub": "",
                    "chips": [("📦", "この商品")] + [("🛒", n) for n in need]}
        if fit.get("alone"):
            more = "・".join(fit.get("more") or [])
            return {"group": group, "ask": ask, "tone": "ok", "answer": "これだけで遊べる", "chips": [],
                    "sub": f"つなぐと広がる：{more}" if more else ""}
        return None
    table, key, ask = {"digital": (fit_groups.CAN, "can", "何ができる？"),
                       "touch": (fit_groups.FEEL, "feel", "どんな感触？")}[group]
    chips = [(table[w][0], w) for w in fit.get(key) or [] if w in table]
    if fit.get("amount"):
        chips.append(("📚", fit["amount"]))
    if not chips:
        return None
    sub = f"{fit['back']}戻る" if fit.get("back") else ""
    return {"group": group, "ask": ask, "tone": "info", "answer": "", "chips": chips, "sub": sub,
            "slow": fit.get("back") == "ゆっくり"}


def _group_tiles(group: str, fit: dict[str, Any], lead: dict[str, Any] | None, maker: str,
                 material: str) -> list[dict[str, str] | None]:
    if group == "link":
        box, more = "・".join(fit.get("box") or []), "・".join(fit.get("more") or [])
        return [_tile("🎁", "箱の中身", "ランダムで選べない", box) if fit.get("blind") else _tile("🎁", "箱の中身", box) if box else None,
                _tile("🔗", "つながる相手", more) if more and not lead else None]
    if group == "digital":
        net = fit.get("net")
        return [None if net is None else _tile("📶" if net else "📵", "スマホ・ネット", "要る" if net else "なしで遊べる"),
                _tile("🔊", "音量", "変えられる") if fit.get("volume") else None]
    stuff = next((name for name, pat in _MATERIAL if re.search(pat, material, re.I)), "")
    return [_tile("🏷️", "作り手", maker, "メーカーを確認ずみ") if maker else None,
            _tile("🧪", "素材", stuff) if stuff else None,
            _tile("🎁", "中身", f"{fit['count']} 個") if fit.get("count", 0) > 1 else None,
            _tile("🫧", "お手入れ", "水で洗える") if fit.get("wash") else None]


_PIECES = re.compile(r"(?<![\d.])(\d{2,4})\s*(ピース|pcs|PCS|パーツ|ピ-ス)")


def _pieces(name: str, texts: list[str]) -> int | None:
    for s in (name, *texts):
        m = _PIECES.search(s)
        if m:
            return int(m[1])
    return None


def fit_panel(article: dict[str, Any], item: dict[str, Any], facts: dict[str, Any], age_months: int | None,
              maker: str = "") -> tuple[dict[str, Any] | None, list[dict[str, str]]]:
    """(問いと答え, 種類ごとの目安を 4 つまで)。分からないものは飛ばす。``maker`` は確かめられたメーカーの名前。"""
    fit = facts.get("fit") if isinstance(facts.get("fit"), dict) else {}
    play = facts.get("play") if isinstance(facts.get("play"), dict) else {}
    p = article.get("product") or {}
    specs = article.get("technical_specs") if isinstance(article.get("technical_specs"), dict) else {}
    other = specs.get("other")
    texts = [str(x) for x in (other if isinstance(other, list) else [other or ""])]
    texts += [str(x) for x in (item.get("features") or [])]
    age, kind = age_tile(age_months, bool(article.get("age_is_estimate"))), facts.get("kind") or "toy"
    tiles: list[dict[str, str] | None]
    if kind == "game" and fit:
        r = people_range(fit.get("people"))
        t = _nums(fit.get("minutes"))
        mins = None
        if t and 0 < max(t) <= 180:
            mins = f"{t[0]:g}〜{t[1]:g} 分" if len(t) > 1 and t[1] > t[0] else f"約 {t[0]:g} 分"
        tiles = [
            _tile("👪", "人数", _people_text(r), "ひとりでも" if fit.get("solo") and r[0] > 1 else "") if r else None,
            _tile("⏱️", "1 回の時間", mins) if mins else None, age,
            _tile("💬", "遊び方", "会話・協力が中心") if fit.get("talk")
            else _tile("🎲", "遊び方", "毎回ちがう展開") if fit.get("vary") or play.get("vary") else None]
    elif kind == "puzzle" and fit:
        n = [int(x) for x in _nums(fit.get("pieces")) if 4 <= x <= 5000]
        tiles = [
            _tile("🧩", "ピース数", "・".join(f"{x:,}" for x in n[:3]),
                  "難しさ違いの合計" if fit.get("step") and len(n) == 1 else "") if n else None, age,
            _tile("🪜", "難しさ", "段階あり") if fit.get("step") or play.get("step") else None,
            _tile("📦", "片付け", "枠・ケースつき") if fit.get("frame") else None,
            size_tile(texts, specs)]
    elif kind == "figure" and fit:
        n = _nums(fit.get("size_cm"))
        moves = fit.get("gimmick") or play.get("split")
        tiles = [
            _tile("📏", "大きさ", f"約 {n[0]:g} cm") if n and 1 <= n[0] <= 120 else None, age,
            _tile("🎮", "楽しみ方", "動かして遊ぶ" if moves and not play.get("end") else "飾る・集める")
            if moves or play.get("end") else None,
            _tile("🎁", "中身", "選べない") if fit.get("blind")
            else _tile("🎁", "付属", "小物・台座など") if fit.get("extras") else None]
    else:
        n = _pieces(str(p.get("name") or ""), texts)
        tiles = [age, size_tile(texts, specs), battery_tile(texts),
                 _tile("🧩", "ピース数", f"{n:,}") if n else None]
    needs_body = play_facts.unit_of(str(p.get("name") or ""), item.get("features") or []) != play_facts.BODY
    group, lead = facts.get("group"), None
    if group in fit_groups.GROUPS:
        if group != "link":
            fit = fit_groups.read_rules(group, article, item)
        lead = fit_lead(group, fit, needs_body)
        own = _group_tiles(group, fit, lead, maker, str(specs.get("material") or ""))
        if fit.get("ac") and tiles[2] and tiles[2]["value"] == "いらない":      # 電池は要らないが電源は要る
            tiles[2] = _tile("🔌", "電源", "ACアダプター")
        # 電子は電池、ほかは対象年齢を先に。今までの目安も、入る分は残す
        tiles = [tiles[2], *own, tiles[0], tiles[1]] if group == "digital" else [*own[:1], tiles[0], *own[1:], *tiles[1:]]
    if needs_body and not (lead and lead["tone"] == "need"):
        tiles.insert(0, _tile("🧩", "使うには", "本体が別に必要"))
    return lead, [t for t in tiles if t][:4]


# ---------------------------------------------------------------- 紙の絵本の 4 つの帯

BOOK_AGE_MAX = 8
# 「お話を聞く」(0) 〜 「いっしょに動く」(100)。picture_book_guide.yaml の fun の種類ごとの位置
_FUN_POS = {"ohanashi": 10, "nagameru": 28, "warai": 45, "oto": 62, "sagasu": 74, "mane": 90}
# 帯の目印。丸ではなく、その本の中身で変わる絵にする (K 2026-12-27)
_FUN_MARK = {"ohanashi": "👂", "nagameru": "👀", "warai": "😆", "oto": "🎵", "sagasu": "👆", "mane": "🤗"}


def _face(age: int) -> str:
    return "👶" if age < 2 else "🧒" if age < 4 else "👧" if age < 6 else "🎒"


def _tree(years: int) -> str:
    return "🌱" if years < 10 else "🌿" if years < 30 else "🌳"


def book_bands(guide: dict[str, Any] | None, now: datetime | None = None) -> list[dict[str, Any]]:
    """紙の絵本の 4 指標。どれも良し悪しではなく「どちら寄りか」。書いていない項目は帯を出さない。"""
    if not guide:
        return []
    text = {r["key"]: r["text"] for r in guide.get("rows") or []}
    year_now = (now or datetime.now(_JST)).year
    out: list[dict[str, Any]] = []
    m = re.search(r"(\d+)\s*(?:歳|才)(?:半)?\s*[〜~～ー-]\s*(?:(\d+)\s*(?:歳|才))?", text.get("age", ""))
    if m:
        lo, hi = int(m[1]), int(m[2]) if m[2] else BOOK_AGE_MAX
        a, b = min(lo, BOOK_AGE_MAX), min(max(hi, lo + 1), BOOK_AGE_MAX)
        out.append({"key": "age", "icon": "🎂", "label": "年齢", "text": f"{lo}〜{hi} 歳" if m[2] else f"{lo} 歳〜",
                    "left": min(92.0, round(a / BOOK_AGE_MAX * 100, 1)),
                    "width": max(8.0, round((b - a) / BOOK_AGE_MAX * 100, 1)),
                    "faces": [_face(a), _face(b)],
                    "marks": ["0", "2", "4", "6", "8 歳〜"]})
    m = re.search(r"(\d+)\s*ページ", text.get("length", ""))
    if m:
        pages = int(m[1])
        t = re.search(r"約\s*(\d+\s*(?:分(?:\s*\d+\s*秒)?|秒))", text["length"])
        out.append({"key": "length", "icon": "⏱️", "label": "1 回の長さ",
                    "text": f"{pages} ページ" + (f"・約 {t[1]}" if t else ""),
                    "pos": round(max(4, min(96, (pages - 12) / 36 * 100)), 1), "worm": True, "mark": "😊",
                    "marks": ["短い", "長い"]})
    fun = guide.get("fun") or []
    pos = [_FUN_POS[f["key"]] for f in fun if f["key"] in _FUN_POS]
    if pos:      # 主な楽しみ方を 2 倍に数える
        x = (pos[0] * 2 + pos[1]) / 3 if len(pos) > 1 else pos[0]
        out.append({"key": "fun", "icon": "🎈", "label": "楽しみ方", "text": fun[0]["label"],
                    "pos": round(x, 1), "mark": _FUN_MARK[fun[0]["key"]], "marks": ["お話を聞く", "いっしょに動く"]})
    m = re.search(r"(19|20)(\d\d)\s*年に", text.get("loved", ""))
    if m:
        year = int(m[1] + m[2])
        out.append({"key": "loved", "icon": "📖", "label": "読まれてきた年数", "text": f"{year} 年から",
                    "pos": round(max(4, min(96, (year_now - year) / 50 * 100)), 1),
                    "mark": _tree(year_now - year), "marks": ["新しい", "50 年以上"]})
    return out


# ---------------------------------------------------------------- 1 ページぶん

def build(article: dict[str, Any], sr: sc.ScoreResult | None, *, asin: str, age_months: int | None,
          usual: dict[str, dict[str, Any]], book_guide: dict[str, Any] | None = None, brand: str = "",
          repo_root: pathlib.Path | None = None) -> dict[str, Any]:
    won = maker_evidence.awards_of(asin, repo_root)
    if book_guide:
        return {"awards": won, "axes": None, "lead": None, "fit": [], "book": book_bands(book_guide), "explain": None}
    facts = play_facts.load(asin, repo_root) or {}
    kind = facts.get("kind") or "toy"
    maker = brand if sr and sr.breakdown["maker_level"] == 3 else ""
    lead, fit = fit_panel(article, play_facts.amazon_item(asin, repo_root), facts, age_months, maker) if sr else (None, [])
    return {"awards": won, "axes": score_panel(sr, usual.get(kind)) if sr else None,
            "lead": lead, "fit": fit if lead or len(fit) >= FIT_MIN else [],
            "book": [], "explain": sc.explain(sr) if sr else None}
