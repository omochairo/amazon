"""比較表の商品名の下に付ける一言ラベル (「いちばん安い」「ピース数がいちばん多い」など)。

表は数字だけだと、どれが何で選ぶ商品かを読者が自分で見比べることになる。答えを先に付ける。
magnet_blocks_page.py・indoor_play_page.py・family_games_page.py が、表 1 つぶんの行ごとに呼ぶ。
見た目はキャラクター別ページの「1位」のバッジ (partials/ip_badges.html) を共用する。

付けるのは、同じ表に出ている数字を見れば読者が確かめられることだけ。次のときは付けない:
  - 1 位が同じ値で並んでいる
  - 行が MIN_ROWS に届かない (2〜3 件の「いちばん」は選ぶ助けにならない)
  - 値の分かる行が KNOWN_SHARE に届かない (「—」が多い表で「いちばん」と言わない)
"""
from __future__ import annotations

from typing import Any, Callable, NamedTuple, Optional

MIN_ROWS = 4
KNOWN_SHARE = 2 / 3


class Metric(NamedTuple):
    label: str
    value: Callable[[dict], Any]  # 行 → 数字。分からなければ None
    lowest: bool = False          # True は小さいほうが 1 位
    # 1 位でもラベルを付けない行 (2 位へは回さない。表の数字と食い違うため)
    skip: Optional[Callable[[dict], bool]] = None


def stocked_out(row: dict) -> bool:
    """表に「在庫切れを観測」と出る商品を、値段で薦めない。"""
    return bool((row.get("xmas") or {}).get("stockout_30d"))


PRICE = Metric("いちばん安い", lambda r: r.get("best_price"), lowest=True, skip=stocked_out)
AGE = Metric("対象年齢がいちばん低い", lambda r: r.get("age_min_months"), lowest=True)


def add_labels(rows: list[dict[str, Any]], metrics: tuple[Metric, ...]) -> None:
    """表 1 つぶんの行に badges (ラベルの list) を足す。1 位の無い行には何も足さない。"""
    if len(rows) < MIN_ROWS:
        return
    for m in metrics:
        known = [(m.value(r), r) for r in rows]
        known = [(v, r) for v, r in known if isinstance(v, (int, float)) and not isinstance(v, bool)]
        if not known or len(known) < len(rows) * KNOWN_SHARE:
            continue
        values = [v for v, _ in known]
        best = min(values) if m.lowest else max(values)
        winners = [r for v, r in known if v == best]
        if len(winners) != 1 or (m.skip and m.skip(winners[0])):
            continue
        winners[0].setdefault("badges", []).append(m.label)
