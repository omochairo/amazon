"""Amazon の商品情報 (amazon.json の title / features) から、買う判断に要る仕様を拾う。

記事の書き手は材料にある仕様をおおむね書くが、ブロック・パズルのピース数は
材料にあっても記事のどこにも出ていないものが 70 本あった (2026-12-06 の実測)。
記事を書き直さずに商品ページの「基本スペック」表へ補うため、build_post.py が
ビルドのたびにここで拾う。記事に既に書いてある項目は足さない。

拾うのは種類ごとに意味のある項目だけ (種類の判定は toy_type.py):
- ピース数: ブロック・積み木 / パズル
- 遊べる人数・遊ぶ時間: ボードゲーム・カードゲーム (正規表現は family_games_page.py と同じ)

迷うものは拾わない: ピース数の候補が 2 つ以上ある (「16ピース／20ピース」の
ような複数の型の一覧) ときは None。
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

import family_games_page
import toy_type

PIECE_TYPES = {"blocks", "puzzle"}
GAME_TYPES = {"games"}

# 「150ピース」「1000 pcs」「88パーツ」。「交換パーツ」のように数の無いものは当たらない。
# 型番の末尾 (「TBB-05 ピースを…」) と、色・袋ごとの数 (「3色各20pcs」「20pcs×3」) は
# 全体のピース数ではないので外す (2026-12-06 の全件照合で見つかった誤り)。
# 範囲・一覧 (「16~20ピース」「8/12/16ピース」) と掛け算 (「3×20pcs」) の後ろ側の数も外す。
# 「1,000ピース」はカンマを外して 1000 と読む。
_PIECE_RE = re.compile(
    r"(?<![\d.,\-A-Za-z])(?<!各)(?<!各\s)(\d{1,3}(?:,\d{3})+|\d{1,5})\s*"
    r"(?:ピース|pcs|PCS|Pcs|パーツ)(?!\s*[×xX]\s*\d)")
# 数の直前がこれなら範囲・一覧・掛け算の一部。1 つでもあれば、その商品のピース数は決めない
_LIST_MARK_RE = re.compile(r"[~〜/・×]\s*$")
# 箇条書きの丸数字 (「②ピースを…」) は NFKC で数字になるので、正規化の前に消す
_CIRCLED_RE = re.compile(r"[①-⑳⓪-⓿❶-➓]")
# 記事の表に既にピース数があるかの判定 (「ピース数: 150」「88パーツ」「150個のパーツ」も含める)
_PIECE_WRITTEN_RE = re.compile(r"ピース|pcs|パーツ数|\d+\s*(?:個の)?パーツ", re.I)
# 記事の表に人数・時間の項目が既にあるか (値の書き方が抽出の正規表現に合わなくても足さない)
_PLAYERS_WRITTEN_RE = re.compile(r"人数|\d\s*人用")
_TIME_WRITTEN_RE = re.compile(r"(?:プレイ|所要|ゲーム|遊ぶ)時間")


def _texts(item: dict[str, Any] | None) -> list[str]:
    if not isinstance(item, dict):
        return []
    out: list[str] = []
    title = item.get("title")
    if isinstance(title, str):
        out.append(title)
    for f in item.get("features") or []:
        if isinstance(f, str):
            out.append(f)
    return [unicodedata.normalize("NFKC", _CIRCLED_RE.sub(" ", s)) for s in out]


def piece_count(item: dict[str, Any] | None) -> str | None:
    """「150ピース」「400ピース以上」「約90ピース」。候補が無い・2 つ以上に割れる・迷うものは None。"""
    found: dict[int, str] = {}
    for s in _texts(item):
        for m in _PIECE_RE.finditer(s):
            if _LIST_MARK_RE.search(s[max(0, m.start() - 3):m.start()]):
                return None
            after = s[m.end():m.end() + 4]
            if re.match(r"\s*[+＋]", after):  # 「480ピース+40枚増量」: 全体の数ではない
                return None
            n = int(m.group(1).replace(",", ""))
            # 「頭・服・ズボンの3パーツ」のような部品の説明は全体の数ではない
            if n < 2 or ("パーツ" in m.group(0) and n < 10):
                continue
            if after.startswith("以上"):
                found[n] = f"{n}ピース以上"
            elif after.startswith("相当"):
                found[n] = f"約{n}ピース"
            else:
                found.setdefault(n, f"{n}ピース")
    if len(found) != 1:
        return None
    return next(iter(found.values()))


def _as_raw(item: dict[str, Any] | None) -> dict[str, Any]:
    # family_games_page の抽出は記事の technical_specs を歩くので、その形に包む
    return {"technical_specs": {"other": _texts(item)}}


_MAX_PLAYERS_RE = re.compile(r"最大\s*(\d{1,2})\s*人")
# 「分」の付いた値だけ読む (「プレイ時間15秒」「プレイ時間: 2〜4人」を分にしない)。
#   15分 / 15分~ / 15分~20分 / 15~20分
_TIME_RE = re.compile(r"(?:プレイ時間|所要時間|ゲーム時間|遊ぶ時間|1ゲーム)[^0-9\n]{0,6}(\d{1,3})\s*"
                      r"(?:分\s*(?:([~〜\-－])\s*(?:(\d{1,3})\s*分)?)?"
                      r"|[~〜\-－]\s*(\d{1,3})\s*分)")


def players(item: dict[str, Any] | None) -> str | None:
    """「2〜4人」「2〜12人」「何人でも」。書いていなければ・迷うものは None。"""
    p = family_games_page.players_of(_as_raw(item))
    if not p:
        return None
    if p["max"] is None and p["min"] > 0:
        # 「2人以上」と「最大12人」が別の行にある (B0DM1XMBLG)
        m = next((m for s in _texts(item) for m in _MAX_PLAYERS_RE.finditer(s)), None)
        if m and int(m.group(1)) > p["min"]:
            return f"{p['min']}〜{int(m.group(1))}人"
    if p["min"] == p["max"] and p["min"] >= 7:
        # 「24人用のビンゴカード」はカードの枚数で、24 人ちょうどで遊ぶ意味ではない
        return None
    return p["label"]


def play_time(item: dict[str, Any] | None) -> str | None:
    """「約10分」「15〜20分」「15分〜」。書いていなければ None。

    family_games_page の正規表現は「15分~20分」の上限と「15分~」の「〜」を落とすので、ここで読み直す。
    """
    for s in _texts(item):
        m = _TIME_RE.search(s)
        if not m:
            continue
        lo = int(m.group(1))
        hi = m.group(3) or m.group(4)
        if hi:
            return f"{lo}〜{int(hi)}分"
        if m.group(2):
            return f"{lo}分〜"
        return f"約{lo}分"
    return None


def types_of(item: dict[str, Any] | None, data: dict[str, Any]) -> list[str]:
    product = data.get("product") if isinstance(data.get("product"), dict) else {}
    tags = [t for t in (data.get("tags") or []) if isinstance(t, str)]
    name = str(product.get("name") or (item or {}).get("title") or "")
    found, _ = toy_type.classify(toy_type.browse_node_names(item), tags, name)
    return found


def missing_spec_lines(data: dict[str, Any], item: dict[str, Any] | None) -> list[str]:
    """記事の technical_specs に無く、Amazon の商品情報から拾えた行 (「ピース数: 150ピース」)。"""
    if not isinstance(item, dict):
        return []
    types = set(types_of(item, data))
    if not types & (PIECE_TYPES | GAME_TYPES):
        return []
    written = family_games_page._spec_strings(data)
    joined = "\n".join(written)
    lines: list[str] = []
    if types & PIECE_TYPES and not _PIECE_WRITTEN_RE.search(joined):
        pc = piece_count(item)
        if pc:
            lines.append(f"ピース数: {pc}")
    if types & GAME_TYPES:
        if family_games_page.players_of(data) is None and not _PLAYERS_WRITTEN_RE.search(joined):
            p = players(item)
            if p:
                lines.append(f"遊べる人数: {p}")
        if family_games_page.play_time_of(data) is None and not _TIME_WRITTEN_RE.search(joined):
            t = play_time(item)
            if t:
                lines.append(f"遊ぶ時間: {t}")
    return lines
