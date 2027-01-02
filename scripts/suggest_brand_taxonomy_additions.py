"""suggest_brand_taxonomy_additions.py

A-6 (epic #1356): GSC weekly の by_query から brand_taxonomy.yaml に
未登録のブランド候補トークンを抽出し、`data/analytics/brand_taxonomy_suggestions.json`
に書き出す read-only スクリプト。

アルゴリズム:
1. brand_taxonomy.yaml 全 canonical + aliases を lowercase で taxonomy set に
2. by_query をループ。impressions >= MIN_IMPRESSIONS の行のみ評価
   (2026-09-06 / brain#18: 20 → 10。12 週分で見て 20 では eligible が母数側で
    枯れていた。実測値は brain#18)
3. クエリを whitespace + 一部記号で tokenize
4. 各 token について:
   - 長さ >= MIN_TOKEN_LEN (default 3) でない → skip
   - brand-like pattern (katakana / 半角ｶﾅ / alphabet / 数字 / ・ . - _ 以外を含まない、
     かつ最低 1 文字は katakana / alphabet) に合わない → skip
   - GENERIC_TOKENS_STOPWORDS に含まれる → skip
   - brand_rejected.yaml (供給側検出器の reviewed-rejected denylist) に完全一致 → skip
   - 既知 taxonomy term との substring 関係 (token in term OR term in token) で
     カバーされている → skip
5. 1 クエリから MAX_TOKENS_PER_QUERY 件以上の新規 token が出た行は、その行ごと
   候補から落とす (英語の商品タイトルをそのまま検索した長いクエリで、ブランド 1 語に
   ゴミが数語ついてくる型。1 行だけで候補表を占有する)。落とした行は
   `suppressed_long_queries` に残すので、人間のレビューからは消えない
6. 残った token を集計 (impressions sum + 代表クエリ Top 3)、上位 N 件を出力

出力は「人間がレビューする候補リスト」であり、auto-PR は安全のため作らない。
open_brand_suggestion_issue.py が単一の weekly Issue として提案を集約する。

Issue: https://github.com/omochairo/amazon/issues/1356 (epic E1 / A-6)
"""
from __future__ import annotations

import argparse
import json
import logging
import pathlib
import re
import sys
from typing import Any

import yaml

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("suggest_brand_taxonomy_additions")

DEFAULT_GSC = "data/analytics/gsc_weekly.json"
DEFAULT_TAXONOMY = "data/brand_taxonomy.yaml"
DEFAULT_REJECTED = "data/brand_rejected.yaml"
DEFAULT_OUT = "data/analytics/brand_taxonomy_suggestions.json"
DEFAULT_MIN_IMPRESSIONS = 10
DEFAULT_MIN_TOKEN_LEN = 3
DEFAULT_TOP_N = 10
DEFAULT_QUERY_EXAMPLES = 3
# 1 クエリあたりの新規 token 数がこれ以上なら、その行はブランド発見の signal ではなく
# 商品タイトルの丸ごと検索とみなす (brain#18)。12 週分に当てて落ちるのは上記の型の
# 1 クエリだけで、他の週の候補は 1 件も減らない
DEFAULT_MAX_TOKENS_PER_QUERY = 4

# クエリトークン分割: whitespace と一部の括弧 / 引用符 / 区切り記号
# (ドット / 中黒 / ハイフンはトークン内に残す。例: "デュエル・マスターズ", "Fisher-Price")
_SPLIT_RE = re.compile(
    r"[\s　\(\)\[\]\{\}「」『』【】\"'"
    r"“”‘’"
    r"!\?,\.。、;:|&+\\/]+"
)

# brand-like: 許容文字のみ
# - 全角カタカナ (U+30A0..U+30FF, 長音符 ー / 中黒 ・ を含む)
# - 半角カタカナ (U+FF65..U+FF9F)
# - 英字 / 数字 / - _
_ALLOWED_RE = re.compile(
    r"^[゠-ヿ･-ﾟa-zA-Z0-9\-_]+$"
)
# 少なくとも 1 文字は katakana or alphabet (長音符・中黒・数字だけのトークンを除く)
_HAS_BRAND_CHAR_RE = re.compile(
    r"[ァ-ヶｦ-ﾝa-zA-Z]"
)
# ASIN の丸ごと検索 (例: "b0hj75x3pn", #10392)。B0 + 英数 8 文字はブランド名にならない
_ASIN_RE = re.compile(r"^[bB]0[0-9a-zA-Z]{8}$")

# 非ブランドのカタカナ / 英字 generic 語 (反復で育てる前提の初期セット)
GENERIC_TOKENS_STOPWORDS: set[str] = {
    # 玩具カテゴリ
    "パズル", "ブロック", "ゲーム", "タブレット", "ロボット", "ピアノ",
    "ドラム", "アルファベット", "アクション", "シリーズ", "セット",
    "カード", "ボックス", "バランス", "テーブル", "スマホ", "ヘッドホン",
    "オモチャ", "トランペット", "チェッカー", "ワイド",
    # 2026-07-11 (#2644): ベイブレードX の商品シリーズ名 (例: "BX-50 ランダムブースターVol.11")。
    # ブランドではないため reject。tokenizer は "." で分割するので "vol" は小文字で登録する。
    "ランダムブースターvol", "ランダムブースター",
    # 2026-09-27 (#8410): キャラクター IP。実メーカーが別 (ピタッとボードはアガツマ製)
    # で、ポケモン/ディズニー (brand_rejected.yaml) と同じ理由で登録しない。
    "アンパンマン",
    # 2026-10-13 (#9362): 「バター スクイーズ」は商品カテゴリ名 (バター形のスクイーズ玩具)。
    # 検索されている「本物」は公式の Mellojoy (navi-brain#208 で taxonomy から外した) で、語そのものはブランドではない。
    "バター", "スクイーズ",
    # 2026-10-18 (#9860): 「BX-53 オールインワンセット」はベイブレードX (タカラトミー、
    # 登録済み) の商品名の一部。セット構成を表す一般語でブランドではない。
    "オールインワンセット", "オールインワン",
    # 2026-11-03 (#10907): 「デジヴァイス リバイバル」はバンダイ (登録済み) のデジモン玩具
    # 「デジヴァイス Ver.REVIVAL」の商品名。ブランドではない。
    "デジヴァイス", "リバイバル",
    # 2026-11-17 (#11730): 「DX Xライズスラッシャー」はバンダイ (登録済み) の仮面ライダーの
    # なりきり武器の商品名。「マジックストリング」は光る紐の玩具の一般的な呼び名。
    "スラッシャー", "xライズスラッシャー", "マジックストリング",
    # 2026-11-30 (#12380): バンダイ (登録済み) の玩具の商品名。「まわして変身！キュアアルカナ
    # スペシャルセット」はセット構成の一般語、「ライダーエグズセット02」「ショットボーンバックル」は
    # 仮面ライダーの変身玩具・付属品。番号違いは末尾の数字を外して落ちる。
    "スペシャルセット", "ライダーエグズセット", "ショットボーンバックル",
    # 2026-12-14 (#12977): 商品名。シャインアルカナロッド=バンダイ、
    # バレットグリフォン・プラレールエアー=タカラトミー、ライバルランブルパック=ハズブロ、
    # おえかきトレーサー=アガツマ。ポケットロボットは「ユーキャンロボット」(未登録) の商品名。
    "シャインアルカナロッド", "バレットグリフォン", "ライバルランブルパック",
    "トレーサー", "エアー", "ポケットロボット",
    # 同: 商品の種類の名前 (複数のブランドが出している) と、キャラクター IP (ブルーイ。アンパンマンと同じ扱い)
    "テンペラクレヨン", "ハンドスピナー", "ブルーイ",
    # 2026-12-21 (#13706): 「キュアアルカナ スペシャルセット」(バンダイ) を続けて書いた検索と、
    # タカラトミーの液晶トイ PixTube の商品名。スターター・ブースターは複数のブランドの
    # セット名・カードの商品名に使う一般語。
    "キュアアルカナスペシャルセット", "ピクチューブ", "スターター", "ブースター",
    # 2026-12-28 (#14598): 「サウンドブック」は音の出る絵本の種類の名前 (silkyroom・Pinkfong など複数のブランドが出している)。
    "サウンドブック",
    # イベント / シーズン
    "ハーフ", "バースデー", "クリスマス", "ハロウィン", "プレゼント", "クリスマスプレゼント",
    "イベント", "セール", "キャンペーン",
    # ターゲット
    "ベビー", "キッズ", "ボーイ", "ガール", "ファミリー",
    # メディア / 商業
    "レビュー", "ランキング", "オリジナル", "クチコミ", "クーポン",
    "メーカー", "ブランド", "サイト", "メディア", "アプリ", "アンケート",
    "ジャンル", "カテゴリ", "リスト",
    # 教育法 / コンセプト
    "プログラミング", "モンテッソーリ", "シュタイナー", "アクティブ",
    # 文房具
    "シール", "ステッカー", "ノート", "クレヨン", "ペン", "リング",
    # 抽象
    "リアル", "デジタル", "アナログ", "ホーム", "アウトドア",
    "スポーツ", "ファッション", "コスメ", "ジュエリー", "スマート",
    # alphabet
    "amazon", "rakuten", "google", "yahoo", "youtube",
    "stem", "diy", "kids", "baby", "toys", "toy",
    "vs", "the", "for", "and", "with",
    "best", "top", "new", "buy", "shop",
}


def load_taxonomy_terms(path: pathlib.Path) -> set[str]:
    """brand_taxonomy.yaml から canonical + aliases を lowercase set として取得。"""
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    terms: set[str] = set()
    for brand in data.get("brands", []):
        canonical = brand.get("canonical")
        if canonical:
            terms.add(str(canonical).lower())
        for alias in brand.get("aliases", []) or []:
            terms.add(str(alias).lower())
    return terms


def load_rejected_terms(path: pathlib.Path) -> set[str]:
    """brand_rejected.yaml の brand を lowercase set で返す (無ければ空)。

    供給側検出器 (suggest_brand_taxonomy_from_catalog.py) が人手レビューで却下した
    ブランドは、指名検索があると本検出器に同じ名前で浮上する (#9362 の ghbunuz)。
    却下の記憶を 1 ファイルに保つため、stopword へ二重登録せずここを読む。
    """
    if not path.exists():
        logger.info("rejected denylist not found (%s) — none excluded", path)
        return set()
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    terms: set[str] = set()
    for entry in data.get("rejected", []) or []:
        brand = str((entry or {}).get("brand") or "").strip()
        if brand:
            terms.add(brand.lower())
    return terms


def is_brand_like(token: str, min_len: int) -> bool:
    if len(token) < min_len:
        return False
    if not _ALLOWED_RE.match(token):
        return False
    if not _HAS_BRAND_CHAR_RE.search(token):
        return False
    if _ASIN_RE.match(token):
        return False
    return True


def covered_by_taxonomy(token_lower: str, taxonomy_terms: set[str]) -> bool:
    """token がいずれかの taxonomy term と substring 関係でカバーされていれば True。"""
    for term in taxonomy_terms:
        if not term:
            continue
        if token_lower == term:
            return True
        if token_lower in term or term in token_lower:
            return True
    return False


def tokenize(query: str) -> list[str]:
    return [t for t in _SPLIT_RE.split(query) if t]


def suggest(gsc: dict[str, Any], taxonomy_terms: set[str], *,
            min_impressions: int = DEFAULT_MIN_IMPRESSIONS,
            min_token_len: int = DEFAULT_MIN_TOKEN_LEN,
            top_n: int = DEFAULT_TOP_N,
            query_examples: int = DEFAULT_QUERY_EXAMPLES,
            max_tokens_per_query: int = DEFAULT_MAX_TOKENS_PER_QUERY,
            rejected_terms: set[str] | None = None) -> dict[str, Any]:
    rejected_terms = rejected_terms or set()
    by_query = gsc.get("by_query", []) or []
    candidates: dict[str, dict[str, Any]] = {}

    eligible = 0
    suppressed: list[dict[str, Any]] = []
    for row in by_query:
        impressions = row.get("impressions", 0)
        if impressions < min_impressions:
            continue
        eligible += 1
        query = row.get("query", "")
        tokens = tokenize(query)
        seen_in_query: set[str] = set()
        new_in_query: list[str] = []
        for token in tokens:
            if not is_brand_like(token, min_token_len):
                continue
            token_lower = token.lower()
            if token_lower in seen_in_query:
                continue
            if token_lower in GENERIC_TOKENS_STOPWORDS:
                continue
            if token_lower in (s.lower() for s in GENERIC_TOKENS_STOPWORDS):
                # already covered above; kept for safety re uppercase
                continue
            # stopword + 数字 (例: "youtube10425", #8410) も同じ generic 語として落とす
            if token_lower.rstrip("0123456789") in GENERIC_TOKENS_STOPWORDS:
                continue
            if token_lower in rejected_terms:
                continue
            if covered_by_taxonomy(token_lower, taxonomy_terms):
                continue
            seen_in_query.add(token_lower)
            new_in_query.append(token)
        if len(new_in_query) >= max_tokens_per_query:
            # ブランド 1 語 + ゴミ数語。行ごと落として suppressed に回す
            suppressed.append({
                "query": query,
                "impressions": impressions,
                "tokens": new_in_query,
            })
            continue
        for token in new_in_query:
            entry = candidates.setdefault(token.lower(), {
                "token": token,
                "impressions_sum": 0,
                "query_count": 0,
                "queries": [],
            })
            entry["impressions_sum"] += impressions
            entry["query_count"] += 1
            entry["queries"].append({
                "query": query,
                "impressions": impressions,
                "clicks": row.get("clicks", 0),
                "ctr": row.get("ctr", 0.0),
                "position": row.get("position", 0.0),
            })

    # トリミング + ソート
    for entry in candidates.values():
        entry["queries"].sort(key=lambda r: r["impressions"], reverse=True)
        entry["queries"] = entry["queries"][:query_examples]

    sorted_candidates = sorted(
        candidates.values(), key=lambda e: e["impressions_sum"], reverse=True,
    )
    sorted_candidates = sorted_candidates[:top_n]

    return {
        "source_range": gsc.get("range"),
        "params": {
            "min_impressions": min_impressions,
            "min_token_len": min_token_len,
            "top_n": top_n,
            "max_tokens_per_query": max_tokens_per_query,
            "taxonomy_term_count": len(taxonomy_terms),
            "rejected_term_count": len(rejected_terms),
        },
        "eligible": eligible,
        "suppressed_long_queries": sorted(
            suppressed, key=lambda r: r["impressions"], reverse=True,
        ),
        "candidates": sorted_candidates,
    }


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--gsc", default=DEFAULT_GSC)
    p.add_argument("--taxonomy", default=DEFAULT_TAXONOMY)
    p.add_argument("--rejected", default=DEFAULT_REJECTED,
                   help="reviewed-rejected denylist YAML (#2196)。完全一致の token を除外する")
    p.add_argument("--out", default=DEFAULT_OUT)
    p.add_argument("--min-impressions", type=int, default=DEFAULT_MIN_IMPRESSIONS)
    p.add_argument("--min-token-len", type=int, default=DEFAULT_MIN_TOKEN_LEN)
    p.add_argument("--top-n", type=int, default=DEFAULT_TOP_N)
    p.add_argument("--max-tokens-per-query", type=int,
                   default=DEFAULT_MAX_TOKENS_PER_QUERY,
                   help="1 クエリからこの件数以上の新規 token が出たら行ごと抑制する")
    args = p.parse_args()

    gsc_path = pathlib.Path(args.gsc)
    tax_path = pathlib.Path(args.taxonomy)
    if not gsc_path.exists():
        logger.error("GSC input not found: %s", gsc_path)
        return 2
    if not tax_path.exists():
        logger.error("taxonomy not found: %s", tax_path)
        return 2

    gsc = json.loads(gsc_path.read_text(encoding="utf-8"))
    taxonomy_terms = load_taxonomy_terms(tax_path)
    logger.info("loaded taxonomy: %d terms", len(taxonomy_terms))
    rejected_terms = load_rejected_terms(pathlib.Path(args.rejected))
    logger.info("loaded rejected denylist: %d brands", len(rejected_terms))

    result = suggest(
        gsc, taxonomy_terms,
        min_impressions=args.min_impressions,
        min_token_len=args.min_token_len,
        top_n=args.top_n,
        max_tokens_per_query=args.max_tokens_per_query,
        rejected_terms=rejected_terms,
    )

    out = pathlib.Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info("wrote %s (%d candidates, eligible=%d, suppressed_long_queries=%d)",
                out, len(result["candidates"]), result["eligible"],
                len(result["suppressed_long_queries"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
