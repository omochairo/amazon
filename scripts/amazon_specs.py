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
# 数の直前がこれなら範囲・一覧・掛け算・足し算 (「39+23ピース」) の一部。
# 1 つでもあれば、その商品のピース数は決めない
_LIST_MARK_RE = re.compile(r"[~〜/・×+＋]\s*$")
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


def _could_be_total(m: re.Match[str]) -> bool:
    # 「頭・服・ズボンの3パーツ」のような部品の説明・「1ピース」は全体の数ではない
    n = int(m.group(1).replace(",", ""))
    return not (n < 2 or ("パーツ" in m.group(0) and n < 10))


def piece_count(item: dict[str, Any] | None) -> str | None:
    """「150ピース」「400ピース以上」「約90ピース」。候補が無い・2 つ以上に割れる・迷うものは None。"""
    found: dict[int, str] = {}
    for s in _texts(item):
        # 「1ピースあたり」「基本の3パーツ」のような全体の数になりえない表記は、内訳の判定にも数えない
        matches = [m for m in _PIECE_RE.finditer(s) if _could_be_total(m)]
        # 「小さいサイズ120ピース、大きいサイズ120ピース」「円ピース 55ピース、バーピース 55ピース」:
        # 読点で区切って次のピース表記が続く内訳の一覧。全体の数ではないので、その項目だけ読み飛ばす
        # (同じ商品のタイトルの「合計240ピース」は読む。2026-12-06。ドミノ 240 個を 120 と読んでいた)
        breakdown: set[int] = set()
        for i in range(len(matches) - 1):
            cur, nxt = matches[i], matches[i + 1]
            if re.match(r"\s*[、,，]", s[cur.end():cur.end() + 3]) and nxt.start() - cur.end() <= 40:
                breakdown.update((i, i + 1))
        for i, m in enumerate(matches):
            if i in breakdown:
                continue
            if _LIST_MARK_RE.search(s[max(0, m.start() - 3):m.start()]):
                return None
            after = s[m.end():m.end() + 4]
            if re.match(r"\s*[+＋]", after):  # 「480ピース+40枚増量」: 全体の数ではない
                return None
            n = int(m.group(1).replace(",", ""))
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


def players(item: dict[str, Any] | None) -> str | None:
    """「2〜4人」「2〜12人」「何人でも」。書いていなければ・迷うものは None (読み方は family_games_page)。"""
    p = family_games_page.players_of(_as_raw(item))
    return p["label"] if p else None


def play_time(item: dict[str, Any] | None) -> str | None:
    """「約10分」「15〜20分」「15分〜」。書いていなければ None (読み方は family_games_page)。"""
    return family_games_page.play_time_of(_as_raw(item))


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


def with_amazon_specs(data: dict[str, Any], item: dict[str, Any] | None) -> dict[str, Any]:
    """missing_spec_lines の行を technical_specs.other に足した「写し」を返す (元の dict は変えない)。

    記事ページ (build_post._attach_amazon_specs) と同じ行を、記事ページ以外の一覧
    (/family-games/ の人数・時間) でも使うため。足す行が無ければ data をそのまま返す。
    """
    lines = missing_spec_lines(data, item)
    if not lines:
        return data
    specs = data.get("technical_specs") if isinstance(data.get("technical_specs"), dict) else {}
    other = specs.get("other")
    if isinstance(other, str):
        other = [other] if other.strip() else []
    elif not isinstance(other, list):
        other = []
    out = dict(data)
    out["technical_specs"] = {**specs, "other": list(other) + lines}
    return out
