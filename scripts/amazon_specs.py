"""Amazon の商品情報 (amazon.json の title / features) から、買う判断に要る仕様を拾う。

記事の書き手は材料にある仕様をおおむね書くが、ブロック・パズルのピース数は
材料にあっても記事のどこにも出ていないものが 70 本あった (2026-12-06 の実測)。
記事を書き直さずに商品ページの「基本スペック」表へ補うため、build_post.py が
ビルドのたびにここで拾う。記事に既に書いてある項目は足さない。

拾うのは種類ごとに意味のある項目だけ (種類の判定は toy_type.py):
- ピース数: ブロック・積み木 / パズル
- 遊べる人数・遊ぶ時間: ボードゲーム・カードゲーム (正規表現は family_games_page.py と同じ)
- 本体の大きさ・重さ: 全種類。「本体サイズ」のように本体と分かるラベルの値だけ (箱・梱包の値は拾わない)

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


# --- 本体の大きさ・重さ (2026-12-27) ---------------------------------------
# 「本体サイズ」のように本体と分かるラベルのすぐ後ろの値だけを拾う。ラベルが「サイズ」だけのものは、
# 箱・カード・1 ピースの大きさのことがあるので拾わない。
# ラベルの前に語が付くもの (「学習時計本体サイズ」「カードの商品サイズ」) も、どの部品か決められないので拾わない。
_LABEL_HEAD = r"(?:^|[\s【\[(■●◆◇・※:、。/▼★☆✅>])"
_BODY = r"(?:商品本体|製品本体|本体|商品|製品)(?:の)?"
_LABEL_TAIL = r"\s*(?:\((?:約|cm|mm|kg|g|幅|奥行き?|高さ|[WDHL×xX*\s/・])+\))?\s*[】\]]?\s*[:/]?\s*"
_N = r"\d{1,4}(?:\.\d+)?(?!\d)"
_U = r"(?:cm|mm|センチ|ミリ)"
_AX = r"(?:幅|横幅|横|奥行き?|高さ|縦|長さ|全長|全高|全幅|厚さ|厚み|直径|[WDHLT])"
_ONE = rf"(?:約\s*)?(?:{_AX}\s*[:]?\s*)?(?:約\s*)?{_N}\s*(?:{_U})?\s*(?:\({_AX}\)|{_AX}(?![A-Za-z]))?"
_VALUES = rf"(?P<v>{_ONE}(?:\s*[×xX*]\s*{_ONE}){{1,2}})"
# (表に出すラベル, 正規表現)。上から順に見て、最初に値が 1 通りに決まったものを使う
_SIZE_RES = (
    ("本体サイズ", re.compile(
        rf"{_LABEL_HEAD}{_BODY}(?:サイズ|寸法|外寸|外形寸法){_LABEL_TAIL}{_VALUES}", re.I)),
    # パズルの「完成サイズ26×37.5cm」
    ("完成サイズ", re.compile(
        rf"{_LABEL_HEAD}(?:完成(?:品|時)?|出来上がり|仕上がり)(?:の)?サイズ{_LABEL_TAIL}{_VALUES}", re.I)),
    # レゴの決まった書き方「サイズ – (約)高さ16cm x 長さ26cm x 幅8cm」。項目の頭にあるものだけ
    # (「サイズ – 車:(約)高さ…」のように部品の名前が挟まるものは当たらない)
    ("サイズ", re.compile(rf"^\s*サイズ\s*[–—-]\s*{_LABEL_TAIL}(?=高さ){_VALUES}", re.I)),
)
_WEIGHT_RE = re.compile(
    rf"{_LABEL_HEAD}{_BODY}(?:重量|重さ){_LABEL_TAIL}"
    rf"(?P<v>(?:約\s*)?{_N}\s*(?:kg|g|グラム|キロ))(?![A-Za-z])", re.I)
# 値のすぐ後ろがこれなら、箱の値・複数の型・幅のある値の一部なので、その商品の値は決めない
_VALUE_BAD_AFTER_RE = re.compile(
    rf"\s*(?:[~〜×x*個枚本台]|[-–—/、,・]\s*(?:約|\d|{_AX}|大|中|小|[SML]サイズ|箱|パッケージ|各)"
    r"|\(?\s*(?:パッケージ|外箱|化粧箱|個箱|箱|ケース|梱包|包装|収納時|折りたたみ|各|\d+\s*(?:個|枚|ピース|台)|[SML]サイズ))", re.I)
# ラベルのすぐ前がこれなら、箱・付属品・複数の型のうちの 1 つの値
_LABEL_BAD_BEFORE_RE = re.compile(r"(?:箱|パッケージ|梱包|包装|ケース|付属品?|パーツ|部品|タイプ|[SML]サイズ)[^。\n]{0,8}$")
# 記事のどこかに大きさ・重さが既に書いてあるか
_SIZE_WRITTEN_RE = re.compile(
    rf"{_N}\s*{_U}?\s*(?:\({_AX}\))?\s*[×xX*]\s*(?:約\s*)?(?:{_AX}\s*)?{_N}\s*{_U}"
    rf"|(?:サイズ|寸法|大きさ|外寸|全長|全高|全幅|直径|幅|高さ|奥行き?|長さ)[^\n。]{{0,12}}?{_N}\s*{_U}", re.I)
_WEIGHT_WRITTEN_RE = re.compile(rf"(?:重さ|重量|本体)[^\n。]{{0,12}}?{_N}\s*(?:kg|g|グラム|キロ)(?![A-Za-z])", re.I)


def _single_value(pattern: re.Pattern[str], item: dict[str, Any] | None) -> str | None:
    """ラベル付きの値がちょうど 1 通りのときだけ返す。無ければ None、2 通り以上・迷う書き方は空文字。"""
    found: dict[str, str] = {}
    for s in _texts(item):
        for m in pattern.finditer(s):
            if _VALUE_BAD_AFTER_RE.match(s, m.end()) or _LABEL_BAD_BEFORE_RE.search(s[:m.start()]):
                return ""
            v = re.sub(r"\s+", "", m.group("v"))
            if "約" in s[m.start():m.start("v")] and "約" not in v:
                # 「(約)高さ16cm」「本体サイズ(約):」
                v = "約" + v if v[0].isdigit() else v + "(約)"
            found.setdefault(re.sub(r"約|\(約\)", "", v).lower(), v)
    if not found:
        return None
    return next(iter(found.values())) if len(found) == 1 else ""


def body_size(item: dict[str, Any] | None) -> tuple[str, str] | None:
    """(ラベル, 値)。「本体サイズ」「約20×15×5cm」。単位の無い値・決めきれないものは None。"""
    for label, pattern in _SIZE_RES:
        v = _single_value(pattern, item)
        if v == "":
            return None          # 本体の値が決められない商品で、別の書き方の値に頼らない
        if v and re.search(_U, v, re.I):
            return label, re.sub(r"[xX*]", "×", v)
    return None


def body_weight(item: dict[str, Any] | None) -> str | None:
    """「約450g」「1.2kg」。決めきれないものは None。"""
    return _single_value(_WEIGHT_RE, item) or None


def _article_text(data: dict[str, Any]) -> str:
    """記事の中の文を全部つなぐ (出典の一覧は記事の文ではないので除く)。"""
    out: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
        elif isinstance(node, str):
            out.append(unicodedata.normalize("NFKC", node))

    walk({k: v for k, v in data.items() if k != "sources"})
    return "\n".join(out)


def _body_lines(data: dict[str, Any], item: dict[str, Any]) -> list[str]:
    """記事に大きさ・重さが無いときだけ、Amazon の商品情報にある本体の値を足す行。"""
    specs = data.get("technical_specs") if isinstance(data.get("technical_specs"), dict) else {}
    size = None if specs.get("dimensions") else body_size(item)
    weight = None if specs.get("weight") else body_weight(item)
    if not (size or weight):
        return []
    text = _article_text(data)
    lines = []
    if size and not _SIZE_WRITTEN_RE.search(text):
        lines.append(f"{size[0]}: {size[1]}")
    if weight and not _WEIGHT_WRITTEN_RE.search(text):
        lines.append(f"本体の重さ: {weight}")
    return lines


def missing_spec_lines(data: dict[str, Any], item: dict[str, Any] | None) -> list[str]:
    """記事の technical_specs に無く、Amazon の商品情報から拾えた行 (「ピース数: 150ピース」)。"""
    if not isinstance(item, dict):
        return []
    types = set(types_of(item, data))
    body = _body_lines(data, item)
    if not types & (PIECE_TYPES | GAME_TYPES):
        return body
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
    return lines + body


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
