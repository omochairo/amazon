"""同じシリーズの型違い (同じブランドで名前がよく似た別の商品の記事) を見つける (navi-brain#211 L3)。

記事ページの「🧭 選び方」の前に型違いの早見表を出すため (build_post) と、型違いへの言及が
まだ無い記事を書き直しの待ちに積むため (writer_lane) に使う。判定は両方で同じこの関数。

判定:
- ブランドが同じ (brand_normalizer の canonical。呼び出し側で正規化して渡す)
- 商品名からブランド名を除いた残りの文字 3-gram の Jaccard が ``MIN_SIMILARITY`` 以上
  (ブランド名は全員に共通なので、残すと別の商品でも似て見える)
- 正規化した商品名が完全に同じもの (ブランド名の書き方だけ違うものを含む) と、自分の名前に
  丸ごと含まれる名前は除く。同じ名前の候補が複数あれば 1 件だけ残す。
  色違い・まとめ買い・同じ商品の別の出品が大半で、
  選び分けの材料にならない (navi-brain#211 の 2 の洗い出しで 45 組を 1 組ずつ見た結果)
- 両方の名前に違うキャラクターが入っているものは除く (ころがスイッチの「ドラえもん」と
  「ウルトラマン」。キャラクターで選ぶ人には型違いにならない)。``character_of`` で渡す
"""
from __future__ import annotations

import re
import unicodedata
from typing import Callable, Iterable

MIN_SIMILARITY = 0.45
MAX_SIBLINGS = 4

# 長音「ー」は語の一部なので消さない (消すと「スーパー」「ブロック」が別の語に近づく)
_PUNCT_RE = re.compile(r"[\s\(\)（）【】\[\]「」『』・,、。!！?？~〜\-_/／:：+＋&＆]+")
_TOKEN_SPLIT_RE = re.compile(r"[\s\(\)（）【】\[\]「」『』・,、。!！?？~〜_/／:：+＋&＆]+")


def _nfkc(s: str) -> str:
    return unicodedata.normalize("NFKC", str(s or "")).lower()


def normalize_name(name: str, brand: str | Iterable[str] | None = None) -> str:
    """比較用の名前。``brand`` (1 語か語の列) を渡すと、その語を名前から除く (長い語から)。"""
    s = _PUNCT_RE.sub("", _nfkc(name))
    words = [brand] if isinstance(brand, str) else list(brand or [])
    for w in sorted({_PUNCT_RE.sub("", _nfkc(w)) for w in words if w}, key=len, reverse=True):
        if len(w) >= 2 and s != w:
            s = s.replace(w, "")
    return s


def _grams(norm: str, n: int = 3) -> frozenset[str]:
    return frozenset(norm[i:i + n] for i in range(max(0, len(norm) - n + 1)))


def similarity(a: str, b: str, brand: str | None = None) -> float:
    ga, gb = _grams(normalize_name(a, brand)), _grams(normalize_name(b, brand))
    if not ga or not gb:
        return 0.0
    return len(ga & gb) / len(ga | gb)


def find_siblings(
    asin: str,
    name: str,
    brand: str | None,
    candidates: Iterable[tuple[str, str, str | None]],
    *,
    character_of: Callable[[str], str | None] | None = None,
    brand_words: Iterable[str] = (),
    min_similarity: float = MIN_SIMILARITY,
    limit: int = MAX_SIBLINGS,
) -> list[tuple[float, str]]:
    """``(類似度, asin)`` を似ている順に最大 ``limit`` 件返す。

    ``candidates`` は ``(asin, 商品名, 正規化したブランド)`` の列。ブランドが無い記事は対象外。
    ``brand_words`` はブランドの別表記 (名前から除く語。brand_normalizer.name_variants)。
    """
    if not brand or not name:
        return []
    strip = [brand, *brand_words]
    own_full = normalize_name(name)
    own_core = normalize_name(name, strip)
    own = _grams(own_core)
    if not own:
        return []
    own_char = character_of(name) if character_of else None
    out: list[tuple[float, str]] = []
    for c_asin, c_name, c_brand in candidates:
        if c_asin == asin or c_brand != brand or not c_name:
            continue
        c_core = normalize_name(c_name, strip)
        # 自分の名前に丸ごと含まれる名前は、選び分けの手がかりになる語を持たない
        # (「たまごっちパラダイス」と色名つきの自分、「グローリーワルキューレLF」と
        # 型番つきの自分 = 同じ商品の別出品)
        if normalize_name(c_name) == own_full or c_core in own_core:
            continue
        g = _grams(c_core)
        if not g:
            continue
        j = len(own & g) / len(own | g)
        if j < min_similarity:
            continue
        if own_char and character_of:
            c_char = character_of(c_name)
            if c_char and c_char != own_char:
                continue
        out.append((round(j, 3), c_asin, c_core))
    out.sort(key=lambda t: (-t[0], t[1]))
    picked: list[tuple[float, str]] = []
    seen: set[str] = set()
    for j, c_asin, c_core in out:
        if c_core in seen:  # 同じ名前の型違いは 1 件だけ (色違いの別記事が並ばないように)
            continue
        seen.add(c_core)
        picked.append((j, c_asin))
        if len(picked) >= limit:
            break
    return picked


def _tokens(name: str) -> list[str]:
    return [t for t in _TOKEN_SPLIT_RE.split(_nfkc(name)) if t]


def distinct_tokens(own_name: str, sibling_name: str) -> list[str]:
    """型違いの名前にだけある語。言及の有無の判定に使う。

    自分と型違いを同じ方法で語に分け、型違いにだけある語を返す。本文の別の語に紛れる短い語は
    隣の語と続けた形にする: 1 文字の語 (「Robot J」の J) と、2 文字以下の英数字の語
    (「EX」「go」) と、どの商品にも付く語 (「セット」「ミニ」)。先頭の語なら次の語と、
    それ以外は前の語と続ける。
    """
    own = set(_tokens(own_name))
    sib = _tokens(sibling_name)
    out: list[str] = []
    for i, t in enumerate(sib):
        if t in own:
            continue
        if _is_weak(t):
            if len(sib) == 1:
                continue
            t = f"{t} {sib[1]}" if i == 0 else f"{sib[i - 1]} {t}"
        if t not in out:
            out.append(t)
    return out


_GENERIC_TOKENS = frozenset({"セット", "ミニ", "版", "用", "付き", "単品", "本体", "シリーズ", "おもちゃ",
                             "知育玩具", "玩具", "新", "new"})


_COUNT_RE = re.compile(r"^[0-9]+[歳才個枚色種本台p]?$")


def _is_weak(tok: str) -> bool:
    """本文の別の語に紛れやすい語: 1 文字・どの商品にも付く語・2 文字以下の英数字・
    数と単位だけの語 (「3歳」「2個」。本文の「3歳以上」に当たる)。"""
    return (len(tok) == 1 or tok in _GENERIC_TOKENS
            or (len(tok) <= 2 and tok.isascii() and tok.isalnum())
            or bool(_COUNT_RE.match(tok)))


def mentions_sibling(text: str, own_name: str, sibling_name: str) -> bool:
    """``text`` (how_to_choose) が型違いに触れているか: 型違いの名前にだけある語が出ていれば真。

    空白の有無の揺れ (「Robot J」「RobotJ」) は区別しない。
    """
    t = _nfkc(text)
    if not t:
        return False
    t_flat = re.sub(r"\s+", "", t)
    return any(tok in t or tok.replace(" ", "") in t_flat
               for tok in distinct_tokens(own_name, sibling_name))
