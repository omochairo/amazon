"""market_prices.py

#4007 follow-up 1 — 楽天/Yahoo の matched JSON 品質ゲート・価格解決ロジックの
共有モジュール。

背景 (#4007):
  ``build_post.py`` は毎ビルド ``data/raw/{rakuten,yahoo}_matched.json`` を
  読んで ``product.prices.{rakuten,yahoo}`` を上書きするが、
  ``build_feature_lists.py`` (/deals/ /cospa/ と年齢/テーマ hub) は記事 JSON の
  凍結値をそのまま使っていたため、記事ページと特集ページで楽天/Yahoo 価格が
  食い違い、停止した古い楽天価格が最安として残って /cospa/ の価格帯バケットが
  誤配置される事故があった。

  本モジュールは元々 ``build_post.py`` にあった quality gate 一式
  (``_matched_passes_quality`` とその依存関数・定数) を移設し、
  ``build_feature_lists.py`` / ``build_category_hubs.py`` からも同じ判定ロジック
  を使えるようにする。ロジック自体は一切変更していない (コピー drift を防ぐため
  build_post.py 側は本モジュールへの薄いエイリアスに変わる)。

Pure aggregation only — 外部 API 呼び出しなし・CLI なし。
"""

from __future__ import annotations

import functools
import html
import json
import pathlib
import re
import unicodedata
import urllib.parse
from datetime import datetime, timedelta, timezone
from typing import Any

import jan_utils

# 前後が英数字でない 10 桁だけ (アフィリエイトのハッシュ等の途中に当てない)
_ASIN_IN_URL = re.compile(r"(?<![a-z0-9])b0[a-z0-9]{8}(?![a-z0-9])")


# 中古 / ジャンク / 訳あり 等のリセラー出品。楽天・Yahoo の出品は状態をタイトルで
# ほぼ自己申告する (API で新品だけに絞る手段が楽天には無い)。照合 (fetch_cross_search)
# と表示 (build_post ほか) の両方がこの 1 つを使う。
# 「リユース」単独は SDGs の工作キット (「エコ リユース ペーパークラフト」) に当たるので、
# 中古の出品の書き方 (【リユース】・リユース品) だけにする。
USED_LISTING_RE = re.compile(
    r"(中古|ジャンク|訳あり|わけあり|【リユース】|リユース品|リファービッシュ|"
    r"再生品|アウトレット|展示品|開封済|(?<![a-z])used(?![a-z])|(?<![a-z])refurb)",
    re.IGNORECASE,
)


def is_used_listing(title: str) -> bool:
    """タイトルが中古/ジャンク等のリセラー出品を自己申告しているか。

    全角英字 (ＵＳＥＤ) も拾うよう NFKC で揃えてから見る。英単語は前後が英字でない
    ときだけ (unused・reused を中古としない。「USED品」は拾う)。
    """
    return bool(title) and bool(USED_LISTING_RE.search(unicodedata.normalize("NFKC", title)))


def is_used_match(matched: dict[str, Any] | None) -> bool:
    """照合済みの出品が中古等か。新品の価格として出さない (Amazon の #12569 と同じ考え)。"""
    return bool(matched) and is_used_listing(str(matched.get("title") or ""))


def other_asin_in_url(url: str, asin: str) -> bool:
    """照合済みとされた販売ページの URL に、別の ASIN が埋まっているか (#9239 / #9244)。

    楽天・Yahoo の出品 URL には Amazon の ASIN を埋めたもの (s-b0xxxxxxxx-...) があり、
    それが対象と違えば照合の誤り (実測: B0HCTDR9ZN の Yahoo 照合先が s-b0bxslrtpj)。
    アフィリエイト URL は中の商品 URL が % エンコードされているので戻してから見る。
    """
    low = urllib.parse.unquote(url or "").lower()
    return any(a != asin.lower() for a in _ASIN_IN_URL.findall(low))


def _listing_url(url: str) -> str:
    """アフィリエイト URL の中の商品ページの URL (クエリと末尾の / は落とす)。"""
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(url or "").query)
    target = (query.get("pc") or query.get("vc_url") or [url or ""])[0]
    parts = urllib.parse.urlsplit(target)
    return f"{parts.netloc}{parts.path}".rstrip("/").lower()


def same_listing(url_a: str, url_b: str) -> bool:
    """2 つの URL が同じ出品のページか。アフィリエイトの ID の違いは見ない。"""
    a, b = _listing_url(url_a), _listing_url(url_b)
    return bool(a) and a == b

# 楽天/Yahoo cross-search 結果を本文の価格グリッドに流し込むときに、
# 検索ヒットしただけで実商品とかけ離れた item (ふるさと納税の高額品など) を
# 弾くためのガード閾値。Amazon 価格を anchor にする。
# Issue #1072 Phase 3-B (2026-05-31): jan_unknown 58 ASIN を救済するため
#   price band を [0.5, 2.0] → [0.4, 2.5] に、coverage を 0.7 → 0.5 に緩和。
#   dry-run (scripts/analyze_threshold_relaxation.py) で +25 件救済を確認、
#   FP の主因は閾値ではなく Mamimami Home 系 search_keyword の品質問題
#   (別 Issue で対処予定)。relax_both preset 採用。
PRICE_BAND_LOW = 0.4   # Amazon 価格の 40% 未満は除外
PRICE_BAND_HIGH = 2.5  # Amazon 価格の 250% 超は除外
# verified=False の existing として keep する場合でも、Amazon の 3.0x 超 / 1/3 未満
# の極端な乖離は別商品確定として丸ごと破棄し、検索フォールバックのみ残す。
# 例: B0F4X462WH (amazon 1579円) yahoo_matched が 14395 円 (9.12x) で Jules が同 URL
#     を埋めていたケース。確度低 badge では「クリックすれば確認できる」と誤読される
#     ので、リンク自体を消して「Yahoo!で検索 →」ボタンに置き換える。
PRICE_BAND_EXTREME = 3.0
# coverage ratio (hits / len(meaningful))。これ未満は borderline 扱いで
# verified=False に格下げ → ※確度低 badge + 検索 fallback 表示。
# 例: kw='Hape ビーズコインドロップス E0328' vs title='Hape ビーズコインドロップス
# E0327' は 2/3=0.67 で borderline (異モデル番号) として捕捉される。
COVERAGE_RATIO = 0.5
# search_keyword を title overlap 判定するときに、汎用すぎて根拠にならない語
GENERIC_TOKENS = frozenset({
    "おもちゃ", "知育玩具", "プレゼント", "誕生日", "ギフト",
    "木製", "木のおもちゃ", "セット", "玩具",
})

# 型番ハイフン揺れを吸収 (例: 'RD-6' vs 'RD−6' / 'EH-2310' vs 'EH−2310').
# title vs kw の substring 判定で false negative を防ぐ。Issue #1140 で
# B09BQMCSFL (kw 'RD-6' vs title 'RD−6') が descriptor 不一致と誤判定された対応。
_HYPHEN_VARIANTS_RE = re.compile(r"[‐‑‒–—―−ー]")
# 中黒 (半角 ﾟ・ U+FF65 / 全角 ・ U+30FB / 半角 ･ U+FF65) を 1 文字に統一。
# 'トイ・ストーリー' vs 'トイ･ストーリー' を同一視。
_MIDDOT_VARIANTS_RE = re.compile(r"[･・]")


def _normalize_for_match(s: str) -> str:
    if not s:
        return s
    s = html.unescape(s)  # '&amp;' → '&' 等の HTML entity を吸収
    s = _HYPHEN_VARIANTS_RE.sub("-", s)
    s = _MIDDOT_VARIANTS_RE.sub("・", s)
    return s


def _is_model_number(token: str) -> bool:
    """ASCII 英数の型番トークン (E3209 / E0328 等) か判定する。

    別 SKU 誤マッチ検出用。>=1 英字 + >=2 数字 + ASCII[英数ハイフン]のみ を満たす
    ものだけ型番とみなす。RD-6 のような 1 桁や 2025 (数字のみ) / Lon-Bi (数字無し)
    は除外し、明確なカタログ型番だけを対象にして false-trip を避ける。
    """
    if not re.fullmatch(r"[A-Za-z0-9\-]+", token):
        return False
    if not any(c.isalpha() for c in token):
        return False
    return sum(c.isdigit() for c in token) >= 2


def _compact_for_model_match(s: str) -> str:
    """型番比較用の正規化: hyphen variants を畳んでから空白/ハイフンを除去し大文字化。

    楽天/Yahoo は Amazon と型番の区切りを変えて載せる (`SMX310` / `SMX 310`、
    `CH-060` / `CH060`、`6381254A` / `CN−6381254−A`)。この比較を型番ガードと
    件数カウントの両方で使い、同じ関数内で判定が食い違わないようにする。
    """
    return re.sub(r"[-\s]", "", _normalize_for_match(s or "")).upper()


# ピース数の表記 (`108pcs` / `160 PCS` / `36ピース` / `23P`)。#9244 で、題名の
# 他の部分がほぼ同じでピース数だけ違う別セット (Jasonwell 108pcs vs 60pcs 等) が
# search_keyword (先頭を切り詰めたもの) だけでは見分けられず gate を通っていた。
# `8/12/16ピース` (段階パズルの 3 枚組) は全部の数を拾う。単独の `P` は区切り
# (空白・括弧・〜・終端) が続くときだけ数える。`500P進呈` (ポイント)・`3Pセット`
# (入り数)・`P16%` を拾わないため
_PIECE_UNIT = r"(?:ピース|pcs|pieces|p(?=$|[\s【】()\[\]〜~/,、]))"
_PIECE_COUNT_RE = re.compile(
    r"(?<!\d)(\d{1,5}(?:\s*/\s*\d{1,5})*)\s*" + _PIECE_UNIT, re.IGNORECASE
)
# `102~960pcs` のような範囲表記は、バリエーションを選ぶ出品ページなので判定しない。
# 区切りに `-` を含めない (`25-284 ピース` のような品番 + ピース数を範囲と誤認する)
_PIECE_RANGE_RE = re.compile(
    r"\d{1,4}\s*(?:ピース|pcs|pieces|p)?\s*[~〜]\s*\d{1,4}\s*" + _PIECE_UNIT,
    re.IGNORECASE,
)


def piece_counts(title: str) -> set[int]:
    """題名に書かれたピース数の集合。範囲表記を含む題名・記載なしは空集合。"""
    # _normalize_for_match は長音「ー」をハイフンに畳むので (ピース → ピ-ス) 使わない
    s = unicodedata.normalize("NFKC", html.unescape(title or ""))
    if _PIECE_RANGE_RE.search(s):
        return set()
    return {int(n) for group in _PIECE_COUNT_RE.findall(s) for n in re.findall(r"\d+", group)}


# 品番らしい ASCII トークン (`34586` / `KM-55` / `25-284` / `GM43110`)
_CODE_TOKEN_RE = re.compile(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)+|[A-Za-z0-9]+")
# 単位付きの数 (`30cm` / `32GB` / `20-30cm` / `12-18m`) は品番ではない
_UNIT_TOKEN_RE = re.compile(
    r"\d+(?:[-.]\d+)*(?:pcs|pieces|p|cm|mm|m|kg|g|ml|l|gb|mb|mah|w|v|hz)", re.IGNORECASE
)


def _code_tokens(title: str) -> list[str]:
    """題名から品番らしいトークンを、型番比較用に正規化して返す。

    数字だけのトークンは 5 桁以上 (4 桁は 1000 ピースや年と区別できない)。
    """
    s = _normalize_for_match(unicodedata.normalize("NFKC", html.unescape(title or "")))
    out = []
    for tok in _CODE_TOKEN_RE.findall(s):
        if _UNIT_TOKEN_RE.fullmatch(tok):
            continue
        digits = sum(c.isdigit() for c in tok)
        has_alpha = any(c.isalpha() for c in tok)
        if ("-" in tok and digits >= 3) or (has_alpha and digits >= 2) or digits >= 5:
            out.append(_compact_for_model_match(tok))
    return out


def _shares_product_code(amazon_title: str, matched_title: str) -> bool:
    """両方の題名に同じ品番が載っているか (ピース数ガードの例外)。

    同じ品番でもピース数の書き方が出品者で揺れる (BRIO 34586 が 49 / 48 ピース、
    エポック社 25-284 が 75 / 63 ピース)。品番が一致するならピース数より品番を信じる。
    比較はトークン単位で、前後に英字の接頭辞・接尾辞が付くのだけ許す
    (`24-200` と `APO-24-200` は同じ、`KM-55` と `KM-550` は別)。
    """
    matched_codes = _code_tokens(matched_title)
    for a in _code_tokens(amazon_title):
        for m in matched_codes:
            if m == a:
                return True
            if m.endswith(a) and not m[-len(a) - 1].isdigit() and not a[0].isalpha():
                return True
            if m.startswith(a) and not m[len(a)].isdigit():
                return True
    return False


def pieces_conflict(amazon_title: str, matched_title: str) -> bool:
    """両方の題名にピース数があって 1 つも一致しない (= 別セット) か (#9244)。

    品番が一致するならピース数の書き方の揺れとみなして False。照合の quality gate と
    fetch_cross_search の候補選び (中央値選択の前) の両方で使う。
    """
    if not amazon_title or not matched_title:
        return False
    amazon_pieces = piece_counts(amazon_title)
    matched_pieces = piece_counts(matched_title)
    return bool(
        amazon_pieces and matched_pieces and not (amazon_pieces & matched_pieces)
        and not _shares_product_code(amazon_title, matched_title)
    )


def _descriptor_hits_title(descriptor: str, title_norm: str, title_tokens_norm: list) -> bool:
    """Issue #1140: descriptor token が title に「実質的に」出現するか。

    1. 正規化後の substring 一致 (タッチペン → 'タッチペン...' を含む title)
    2. title token が descriptor の substring (タッチペン付 ⊃ タッチペン)
       → suffix 表記揺れ (付/版/セット) を吸収
    3. 先頭/末尾の punctuation を剥がして再判定 ('-Switch' → 'Switch')
    """
    d = _normalize_for_match(descriptor)
    if d in title_norm:
        return True
    for tt in title_tokens_norm:
        if len(tt) >= 3 and tt in d:
            return True
    d_stripped = d.strip("-_/.,;:!?()[]{}<>")
    if d_stripped and d_stripped != d and len(d_stripped) >= 3 and d_stripped in title_norm:
        return True
    return False


def load_matched_index(path: pathlib.Path) -> dict[str, dict[str, Any]]:
    """data/raw/{rakuten,yahoo}_matched.json を ``{asin: item}`` に展開。"""
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}
    index: dict[str, dict[str, Any]] = {}
    for it in data.get("items", []):
        if not isinstance(it, dict):
            continue
        asin = it.get("matched_asin") or it.get("asin")
        if asin:
            index[asin] = it
    return index


_LEGO_RE = re.compile(r"レゴ|(?<![a-z])lego(?![a-z])", re.IGNORECASE)
# レゴの品番は 5 桁の数字。金額・ピース数・長い番号 (JAN など) の一部は拾わない
_LEGO_SET_NUMBER_RE = re.compile(
    r"(?<![\dA-Za-z,¥\\-])(?<!\d\.)(?<!¥ )(\d{5})"
    r"(?![\dA-Za-z]|-\d{2}|[.,]\d|\s*(?:円|税込|\(税込|ピース|pcs|pieces|[個点枚本](?![ぁ-んァ-ヶ一-龠])))",
    re.IGNORECASE,
)


def _lego_set_numbers(title: str) -> set[str]:
    """題名に書かれたレゴの品番の集合。レゴと書かれていない題名は空集合。"""
    s = unicodedata.normalize("NFKC", html.unescape(title or ""))
    return set(_LEGO_SET_NUMBER_RE.findall(s)) if _LEGO_RE.search(s) else set()


def lego_set_conflict(amazon_title: str, matched_title: str) -> bool:
    """両方の題名にレゴの品番があって 1 つも一致しない (= 別のセット) か。

    ショップの型番は出品者の管理コードのことがあるので一般には比べないが (#9244)、
    レゴの 5 桁はメーカーの品番で、ショップもほぼそのまま題名に書く。2026-12-15 の main で、
    両方に品番がある楽天・Yahoo の照合 514 件のうち食い違いは 14 件。すべて商品名での
    照合で、別の品番だった (デュプロ 10448 に 10478 の価格など。JAN の照合では 0 件)。
    """
    a, b = _lego_set_numbers(amazon_title), _lego_set_numbers(matched_title)
    return bool(a and b and not (a & b))


_URL_JAN_RE = re.compile(r"(?<![0-9])[0-9]{13}(?![0-9])")


def _url_jans(url: str) -> set[str]:
    """商品ページの URL に書かれた JAN (13 桁・チェックディジットの合うもの) の集合。

    978 / 979 (本の ISBN) と 2 始まり (店の中だけの番号) は、JAN と別に付く番号なので拾わない。
    12 桁はショップの商品番号と見分けられないので拾わない。
    """
    found = set()
    for code in _URL_JAN_RE.findall(_listing_url(url).partition("/")[2]):
        total = sum(int(c) * (3 if i % 2 else 1) for i, c in enumerate(code[:12]))
        if (10 - total % 10) % 10 == int(code[12]) and not code.startswith(("2", "978", "979")):
            found.add(code)
    return found


def _plain_number_codes(title: str) -> set[str]:
    """題名にある数字だけの品番 (プラントイの 5105 など)。西暦・金額・数量は拾わない。"""
    s = unicodedata.normalize("NFKC", html.unescape(title or ""))
    return set(re.findall(
        r"(?<![\dA-Za-z.,¥])(?!(?:19|20)\d\d(?!\d))\d{4,6}"
        r"(?![\dA-Za-z.,]|\s*(?:円|年|税込|\(税込|ピース|pcs|pieces|[個点枚本粒問語曲種回]))", s, re.IGNORECASE))


def url_jan_conflict(matched: dict[str, Any], amazon_title: str) -> bool:
    """商品名での照合で、出品の URL の JAN が Amazon の JAN と違い、共通の品番も無いか。

    ショップは商品ページの URL に JAN をよく使う。同じ商品でも改版・輸入元の違いで JAN が
    2 つあることがあるので、両方の題名に同じ品番があれば別商品とはみなさない。JAN で引いた
    照合は、旧 JAN のままの URL がほとんどなので判定しない。
    """
    if not amazon_title or matched.get("_match_method") in JAN_MATCH_METHODS:
        return False
    jan = jan_utils.to_ean13(str(matched.get("jan_code") or ""))
    if not re.fullmatch(r"[0-9]{13}", jan):
        return False
    found = _url_jans(matched.get("url") or "")
    if not found or jan in found:
        return False
    title = matched.get("title") or ""
    return not (_shares_product_code(amazon_title, title)
                or _plain_number_codes(amazon_title) & _plain_number_codes(title))


LISTING_REJECTS_PATH = pathlib.Path(__file__).resolve().parent.parent / "data" / "listing_rejects.json"


@functools.lru_cache(maxsize=None)
def load_listing_rejects(path: pathlib.Path) -> frozenset[tuple[str, str]]:
    """data/listing_rejects.json を (ASIN, 出品ページ) の集合にする。無い・壊れているときは空。"""
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return frozenset()
    rows = doc.get("rejected") if isinstance(doc, dict) else None
    return frozenset(
        (row["asin"], _listing_url(row["url"])) for row in (rows if isinstance(rows, list) else [])
        if isinstance(row, dict) and isinstance(row.get("asin"), str) and isinstance(row.get("url"), str)
        and row["asin"] and row["url"]
    )


def is_rejected_listing(asin: str, url: str) -> bool:
    """題名を見比べて別の商品と確かめた組か (2026-12-15)。

    商品名だけの照合は、検索語の一部が合えば通る。記事のある確認済み 664 件を見たところ、
    約 3 割が別の商品だった (しろたんの福袋におせちなど)。題名の近さ・検索語の一致率では
    正しい照合と分けられなかったので、確かめた組を一覧で止める。
    """
    if not (asin and url):
        return False
    key = (asin, _listing_url(url))
    return (key in load_listing_rejects(LISTING_REJECTS_PATH)
            or load_listing_checks(LISTING_CHECKS_PATH).get(key) == "other")


# 商品名だけの照合を AI が見比べた結果の台帳。書くのは scripts/listing_review.py
LISTING_CHECKS_PATH = LISTING_REJECTS_PATH.with_name("listing_checks.json")


@functools.lru_cache(maxsize=None)
def load_listing_checks(path: pathlib.Path) -> dict[tuple[str, str], str]:
    """data/listing_checks.json を {(ASIN, 出品ページ): 判定} にする。無い・壊れているときは空。"""
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    rows = doc.get("checked") if isinstance(doc, dict) else None
    return {
        (row["asin"], _listing_url(row["url"])): row.get("verdict")
        for row in (rows if isinstance(rows, list) else [])
        if isinstance(row, dict) and isinstance(row.get("asin"), str) and isinstance(row.get("url"), str)
    }


def is_unreviewed_text_match(matched: dict[str, Any]) -> bool:
    """商品名だけの照合で、「同じ商品」と確かめた台帳にまだ無いか (2026-12-15)。

    JAN で引いた照合は対象にしない。どの商品か・どの出品か分からないものは判定しない。
    """
    asin, url = matched.get("matched_asin") or "", matched.get("url") or ""
    if not asin or not url or matched.get("_match_method") in JAN_MATCH_METHODS:
        return False
    return load_listing_checks(LISTING_CHECKS_PATH).get((asin, _listing_url(url))) != "same"


def is_held_for_review(matched: dict[str, Any] | None) -> bool:
    """商品名だけの照合で、同じ商品と確かめていない (見比べ待ち・決められない) ので価格を出さない組か。

    記事に写された価格はたいてい同じ出品のものなので、これが True なら記事の側の価格も使わない。
    ほかの検査 (価格帯・題名の語など) に落ちた組も同じ。2026-12-16 に見たところ、検査に落ちた
    商品名だけの照合が記事に写されて「※確度低」で出ていた 93 組のうち、50 組以上が別の商品だった
    (乗用玩具に焼き菓子、ぬいぐるみに絵本など)。
    """
    return bool(matched) and is_unreviewed_text_match(matched)


def awaits_listing_review(matched: dict[str, Any]) -> bool:
    """これから見比べる組か (台帳に same / other / unsure のどれも無い)。"""
    return (is_unreviewed_text_match(matched)
            and (matched["matched_asin"], _listing_url(matched["url"]))
            not in load_listing_checks(LISTING_CHECKS_PATH))


def is_other_product_link(url: str, asin: str) -> bool:
    """記事に写された楽天・Yahoo のリンクが、別の商品の出品ページだと分かっているか。"""
    return other_asin_in_url(url, asin) or is_rejected_listing(asin, url)


def other_product_conflict(matched: dict[str, Any], amazon_title: str) -> bool:
    """照合先が別の商品だと、確かめた一覧・品番・JAN・まとめ売りの題名のどれかから言い切れるか。"""
    return (is_rejected_listing(matched.get("matched_asin") or "", matched.get("url") or "")
            or lego_set_conflict(amazon_title, matched.get("title") or "")
            or url_jan_conflict(matched, amazon_title)
            # まとめ売り・AC アダプター付きは、JAN が同じでも本体だけの価格ではない (navi-brain#309)
            or is_set_sale_listing(matched, amazon_title))


# まとめ売り・互換品・付属品の語 (#12305)。JAN の照合で題名の判定を外すかどうかにだけ使う
_BUNDLE_OR_ACCESSORY_RE = re.compile(
    r"(\d+\s*(?:個|点|本|枚|台|箱)?\s*(?:セット|組|入り?)|まとめ(?:売り|買い)?|互換|専用|交換用|替え|"
    r"ケース|カバー|フィルム|保護|部品|パーツ|付属品|アクセサリ)"
)


def bundle_or_accessory_conflict(amazon_title: str, shop_title: str) -> bool:
    """ショップの題名にだけ、まとめ売り・互換品・付属品の語があるか。

    Amazon の題名にも同じ語があれば (追加パーツの商品など) 衝突とみなさない。
    Amazon の題名が無いときは、ショップの題名に語があれば衝突とみなす。
    """
    # _normalize_for_match は長音「ー」もハイフンにするので (パーツ → パ-ツ)、ここでは使わない
    def _norm(t: str) -> str:
        return unicodedata.normalize("NFKC", html.unescape(t or ""))

    shop_hits = {m.group(0) for m in _BUNDLE_OR_ACCESSORY_RE.finditer(_norm(shop_title))}
    if not shop_hits:
        return False
    amazon_norm = _norm(amazon_title)
    # 「2個セット」が「12個セット」の一部に当たらないよう、数字の途中からは数えない
    return any(not re.search((r"(?<!\d)" if h[0].isdigit() else "") + re.escape(h), amazon_norm) for h in shop_hits)


# 本体だけの商品に、2〜3 個のまとめ売りや AC アダプター・ペン付きの出品が当たったときの語 (navi-brain#309)。
# 上の語より狭く、これだけで不合格にする。「まとめ買いで 15% オフ」「12個セット」は拾わない
_SET_SALE_RE = re.compile(
    r"(?<![\d.])[23]\s*(?:個|台|本|種類?|箱|袋|パック)\s*セット"
    r"|セット\s*[×xX]\s*[2-9](?!\d)|(?:×\s*|(?<![A-Za-z])[xX])[2-9]\s*(?:個|台|本|箱|袋)?\s*セット"
    r"|AC\s*セット|AC\s*アダプター?\s*セット|(?:純正|専用|\+\s*(?:バンダイ)?)\s*AC\s*アダプター?(?!ー|\s*は?\s*[(【\[]?\s*(?:別売|別途|非同梱|不要|な[しい]|無し|対応|使用可))"
    r"|ペン付き?\s*セット"
)


def set_sale_conflict(amazon_title: str, shop_title: str) -> bool:
    """ショップの題名だけが、まとめ売り・AC アダプター付き・ペン付きのセットだと言っているか。

    数え方の違い (2本セットと 2個セット) は同じとみなす。Amazon の題名が無ければ判定しない。
    """
    def _norm(t: str) -> str:
        return unicodedata.normalize("NFKC", html.unescape(t or ""))

    def _core(t: str) -> str:
        t = re.sub(r"\s+", "", t)
        return re.sub(r"(?<=付)き|(?<=\d)(?:個|台|本|種類?|箱|袋|パック)(?=セット)", "", t)

    if not amazon_title:
        return False
    amazon = _core(_norm(amazon_title))
    for m in _SET_SALE_RE.finditer(_norm(shop_title)):
        hit = m.group(0)
        if "AC" in hit:
            if not re.search(r"AC(?:セット|アダプタ)|アダプター?付", amazon):
                return True
        elif not re.search(r"(?<!\d)" + re.escape(_core(hit)), amazon):
            return True
    return False


def is_set_sale_listing(matched: dict[str, Any], amazon_title: str) -> bool:
    """照合した出品がまとめ売り・付属品付きか。台帳で「同じ商品」とした組は除く。"""
    if not set_sale_conflict(amazon_title, matched.get("title") or ""):
        return False
    key = (matched.get("matched_asin") or "", _listing_url(matched.get("url") or ""))
    return load_listing_checks(LISTING_CHECKS_PATH).get(key) != "same"


# fetch_cross_search が JAN で照合したときの _match_method (楽天 Books・楽天市場・Yahoo)
JAN_MATCH_METHODS = frozenset({"jan_books", "jan_ichiba", "jan"})


def matched_passes_quality(
    matched: dict[str, Any],
    amazon_price: int,
    *,
    price_low: float = PRICE_BAND_LOW,
    price_high: float = PRICE_BAND_HIGH,
    coverage_ratio: float = COVERAGE_RATIO,
    hits_threshold_multi: int = 2,
    amazon_title: str = "",
    require_review: bool = True,
) -> bool:
    """Phase 2 quality gate: 価格帯と検索語タイトル overlap で誤マッチを弾く。

    - Amazon 価格 (>0) を anchor に [price_low, price_high] 帯外を除外 (ふるさと納税対策)。
    - search_keyword のうち汎用語を除いた meaningful token が、matched title に
      閾値以上一致しているかを確認 (median band 選出後の無関係 hit 除外)。
    - ``amazon_title`` (Amazon 側の商品名) を渡すと、両方の題名にピース数があって
      1 つも一致しないものを別セットとして弾く (#9244)。空なら判定しない。

    閾値は keyword-only 引数で上書き可能 (デフォルト = 本番 `PRICE_BAND_*` 定数)。
    analyze_threshold_relaxation の dry-run がこの 1 関数を直接呼ぶことで、
    判定ロジックのコピー drift (#2723) を構造的に排除する。

    ``_gone_at`` (refresh_shop_prices.py が「商品ページが 2 回続けて見つからない」と
    付けた印) があるものは不合格にする (#12305)。価格・最安値・購入ボタンから外れる。
    中古・ジャンク等の出品 (``is_used_listing``) も不合格にする。

    商品名だけの照合は、題名を見比べて同じ商品と確かめたもの (``is_unreviewed_text_match``) だけを通す。
    ``require_review=False`` はその条件を外す (見比べる相手を選ぶとき・低信頼の探し直しを選ぶとき)。
    """
    if require_review and is_unreviewed_text_match(matched):
        return False
    if matched.get("_gone_at") or is_used_match(matched):
        return False
    title = matched.get("title") or ""
    try:
        price = int(matched.get("price") or 0)
    except (TypeError, ValueError):
        price = 0
    if not title or price <= 0:
        return False

    # 照合先 URL に別の ASIN が埋まっていれば別商品の出品 (#9244)。価格帯や題名が
    # 近くても通さない (同シリーズの別 SKU が題名 overlap で通ってしまうため)
    matched_asin = matched.get("matched_asin") or ""
    if matched_asin and other_asin_in_url(matched.get("url") or "", matched_asin):
        return False

    if amazon_price > 0:
        if price < amazon_price * price_low:
            return False
        if price > amazon_price * price_high:
            return False

    # ピース数ガード (#9244): 型番・色も試したが、型番は出品者の管理コード、色は
    # 「赤ちゃん」の「赤」や「黒 / ブラック」の表記揺れで誤検出の方が多かったので入れない
    if pieces_conflict(amazon_title, title):
        return False

    # レゴの品番や URL の JAN が食い違うものは別の商品 (題名の語はほとんど同じなので下の判定を通ってしまう)
    if other_product_conflict(matched, amazon_title):
        return False

    # JAN (EAN) で引いた照合は同じ商品なので、下の型番・題名の語の判定はかけない (#12305)。
    # 検索語の型番 (BC-011 など) をショップが題名に書かない・語の言い回しが違うだけで、
    # 正しい照合が楽天 970 件・Yahoo 1,127 件落ちていた (2026-12-13 の main。記事のある
    # ASIN では楽天 534・Yahoo 604)。抜き取り 40 件で同じ商品でなかったのは 1〜2 件
    # (まとめ売り・互換品の出品)。価格帯・別 ASIN の URL・ピース数・中古・消えた商品の判定は残す。
    # ただし次のときは裏付けが足りないので、今までどおり下の判定をかける (agy のレビュー):
    #   - Amazon の価格が無い (価格帯で外れ値を弾けない)
    #   - ショップの題名にだけ、まとめ売り・互換品・付属品の語がある (楽天市場の JAN は自由文検索で、
    #     JAN を説明に書いた別の出品も当たる)
    if (
        matched.get("_match_method") in JAN_MATCH_METHODS
        and amazon_price > 0
        and not bundle_or_accessory_conflict(amazon_title, title)
    ):
        return True

    kw = matched.get("search_keyword") or ""
    kw_tokens = [t for t in re.split(r"\s+", kw) if len(t) >= 2]

    # 型番ガード: search_keyword に ASCII 型番 (E3209 等) があるのに matched title に
    # 一つも存在しなければ別 SKU の誤マッチとして弾く。同ブランド別商品
    # (Hape レジカウンター E3209 vs ファーマーズマーケットの食べ物セット) が
    # カテゴリ語「ままごと」一致だけで通過し、quality_gate の reseller-pricing
    # check を誤発火させる事故 (B0CDTQWRN1) を source で断つ。
    title_compact = _compact_for_model_match(title)
    model_tokens = [t for t in kw_tokens if _is_model_number(t)]
    if model_tokens:
        if not any(_compact_for_model_match(m) in title_compact for m in model_tokens):
            return False

    meaningful = [t for t in kw_tokens if t not in GENERIC_TOKENS]
    if not meaningful:
        return True  # 区別語が無ければ cross-search 側 median band の選出を尊重
    title_norm = _normalize_for_match(title)

    def _token_hits_title(token: str) -> bool:
        """token が title に出現するか。

        型番だけは上の型番ガードと**同じ比較** (空白/ハイフン除去) を使う。
        揃えないと、同じ関数の中で同じ型番が「ガードでは一致・件数では不一致」に
        なる。実際に楽天/Yahoo は型番の区切りを Amazon と変えて載せるため
        (`SMX310` を `SMX 310`、`CH-060` を `CH060`、`6381254A` を `CN−6381254−A`)、
        正しいマッチが hits に数えられず verified=False へ落ちていた。
        実測 (2026-08-19): 未検証リンク 864 件中 9 件がこれで、いずれも目視で
        同一商品。逆に落ちるものは 0 件。
        """
        if _normalize_for_match(token) in title_norm:
            return True
        if _is_model_number(token):
            return _compact_for_model_match(token) in title_compact
        return False

    hits = sum(1 for t in meaningful if _token_hits_title(t))
    threshold = hits_threshold_multi if len(meaningful) >= 2 else 1
    if hits < threshold:
        return False
    # 絶対 hits 数を満たしても、meaningful 全体に占める割合が低いマッチは
    # シリーズ違い/別モデルの誤マッチが多いため verified=False に格下げ。
    if hits / len(meaningful) < coverage_ratio:
        return False
    # Issue #1140: 非ブランド descriptor 一致を必須化。
    # search_keyword は extract_search_keyword で「brand head (先頭 1-2 token) +
    # descriptor」の構造になる。Mamimami Home のようなカテゴリ横断ブランドだと
    # brand head だけが title と一致して通過し、descriptor (ティッシュ/積み木/楽器)
    # が別商品とずれていても FP として救済されてしまう (relax_both で 4 件確認)。
    # kw と matched title の共通 leading token prefix を brand head とみなし、
    # それ以外の descriptor から最低 1 token は title に含まれることを要求する。
    title_tokens = [t for t in re.split(r"\s+", title) if t]
    prefix_len = 0
    for kt, tt in zip(kw_tokens, title_tokens):
        if _normalize_for_match(kt) == _normalize_for_match(tt):
            prefix_len += 1
        else:
            break
    if prefix_len >= 1:
        descriptor = [
            t for t in kw_tokens[prefix_len:]
            if len(t) >= 2 and t not in GENERIC_TOKENS
        ]
        if descriptor:
            title_tokens_norm = [_normalize_for_match(t) for t in title_tokens if len(t) >= 2]
            if not any(_descriptor_hits_title(d, title_norm, title_tokens_norm) for d in descriptor):
                return False
    return True


# --- 楽天・Yahoo の価格の鮮度 (#12305) ------------------------------------------------
# refresh_shop_prices.py がマッチ済みの商品を 7 日で一巡して確かめ直す。確認日が
# SHOP_PRICE_STALE_DAYS より古い価格は、価格・最安値の表示から外してリンクだけ残す
# (K の決定 2026-11-27・案 1)。
# ただし確かめ直しが書き込みで動き始めてから SHOP_REFRESH_WARMUP_DAYS たつまでは隠さない。
# 導入時点では楽天の約 8 割が 30 日より古く、一巡する前に隠すと大半の価格が消えるため。
# 動き始めた時刻は data/raw/_shop_refresh_state.json の first_write_at。
SHOP_PRICE_STALE_DAYS = 14
SHOP_REFRESH_WARMUP_DAYS = 8
SHOP_REFRESH_STATE_FILE = "_shop_refresh_state.json"


def _parse_utc(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def stale_cutoff(raw_root: pathlib.Path, now: datetime | None = None) -> datetime | None:
    """これより前に確かめた価格は古いとみなす時刻。まだ隠し始めないときは None。"""
    path = pathlib.Path(raw_root) / SHOP_REFRESH_STATE_FILE
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    first = _parse_utc(state.get("first_write_at")) if isinstance(state, dict) else None
    if first is None:
        return None
    now = now or datetime.now(timezone.utc)
    if now - first < timedelta(days=SHOP_REFRESH_WARMUP_DAYS):
        return None
    return now - timedelta(days=SHOP_PRICE_STALE_DAYS)


def is_gone(matched: dict[str, Any] | None) -> bool:
    """商品ページが 2 回続けて見つからなかった印があるか。"""
    return bool(matched) and bool(matched.get("_gone_at"))


def is_unusable(matched: dict[str, Any] | None) -> bool:
    """照合済みの出品を価格に使えないか (消えた・中古等)。

    どちらも記事 JSON に写された価格がたいてい同じ出品なので、それにも戻さない。
    """
    return is_gone(matched) or is_used_match(matched)


def is_stale(matched: dict[str, Any] | None, cutoff: datetime | None) -> bool:
    """確認日が cutoff より古いか (確認日が無いものも古い扱い)。cutoff が None なら False。"""
    if cutoff is None or not matched:
        return False
    checked = _parse_utc(matched.get("_refreshed_at"))
    return checked is None or checked < cutoff


def resolve_price(
    existing_price: int,
    matched: dict[str, Any] | None,
    amazon_price: int,
    amazon_title: str = "",
    *,
    cutoff: datetime | None = None,
    existing_url: str = "",
) -> int:
    """楽天/Yahoo の「価格数値」を優先順位に沿って 1 つ解決する (#4007 follow-up 1)。

    ``build_post._attach_market_prices`` の価格解決優先順位のうち、価格の
    数値だけを再現した軽量版 (verified フラグ・search_url フォールバック・
    確度低 badge 用の分岐は build_post 側の責務のまま持たせる)。

    優先順位:
      1. ``matched`` があり ``matched_passes_quality`` を通る →
         matched の price (int 化失敗は 0)。
      2. そうでなく ``existing_price`` が正で、かつ Amazon 価格に対して
         extreme outlier (``PRICE_BAND_EXTREME`` = 3.0x 超 / 1/3 未満) でない
         → ``existing_price`` をそのまま維持。
      3. それ以外 (matched が gate 落ち かつ existing が extreme、または
         existing が無い) → 0 (= 最安候補から外れる)。

    ``existing_url`` は記事に写されたリンク。渡すと、別の商品・確かめていない照合とは
    別の出品のものなら、build_post と同じく ``existing_price`` を残す。
    """
    # 消えた商品・中古等の出品は、記事に写された古い価格 (たいてい同じ出品) も使わない (#12305)
    if is_unusable(matched):
        return 0
    # 照合先が別の商品・確かめていない商品名だけの照合のときは、記事に写された価格もたいてい
    # 同じ出品のものなので外す。記事のリンクが分かるときは、build_post と同じく出品の URL で見分ける
    if matched and (other_product_conflict(matched, amazon_title) or is_held_for_review(matched)) and (
        not existing_url or same_listing(existing_url, matched.get("url") or "")
    ):
        return 0
    if matched and matched_passes_quality(matched, amazon_price, amazon_title=amazon_title):
        if is_stale(matched, cutoff):
            return 0
        try:
            return int(matched.get("price") or 0)
        except (TypeError, ValueError):
            return 0

    if existing_price > 0:
        extreme = (
            amazon_price > 0 and (
                existing_price > amazon_price * PRICE_BAND_EXTREME
                or existing_price < amazon_price / PRICE_BAND_EXTREME
            )
        )
        if not extreme:
            return existing_price

    return 0
