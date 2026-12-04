"""amazon_condition.py

Amazon の出品の「新品 / 中古」を見分ける (中古の価格を新品の値下げと取り違えない)。

背景:
  Creators API の ``offersV2.listings`` は商品ページの Buy Box の出品を返す。
  新品の在庫が無くなると中古の出品が Buy Box を取り、その価格が
  ``listings[0].price`` に入る。``condition`` を取っていなかったので、
  22,724 円の商品が中古の 4,280 円になったのを「72% OFF の値下げ」と判定し、
  /price/ と商品ページの最安値に出していた。

設計:
  - ``offersV2.listings.condition`` (``{"value": "New"|"Used"|"Refurbished"|
    "Unknown", "subCondition": ..., "conditionNote": ...}``) を取り、
    新品でない出品の価格は **新品の価格の欄 (price / p) に入れない**。
    別の欄 (``used_price`` / ``condition``) に分けて保存する。
  - 新品の価格を読む既存の処理 (/price/・最安値・OFF バッジ・セール集計・
    在庫の分類) は何も変えなくても中古を拾わない。在庫の文言は
    ``NEW_UNAVAILABLE_TEXT`` にして、既存の分類が「新品は在庫切れ」と読むようにする。
  - 中古だと明示するのは表示側だけ (post.md.j2 の価格カードが ``used_price`` /
    ``condition`` を読む。ラベルの対応表もそちらにある)。
  - condition が取れない (旧データ・resource 未取得) ときは従来どおり新品扱い。
"""
from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

NEW = "new"

# 中古だけが出品されているときの在庫の文言。stock_status / buy_offer_rules /
# price_overlay の「在庫切れ」判定はどれも部分一致で "在庫切れ" を見るので、
# 新品は買えないものとして一貫して扱われる。「残り」「在庫あり」を含めないこと。
NEW_UNAVAILABLE_TEXT = "新品は在庫切れ（中古の出品のみ）"

def _get(obj: Any, *keys: str) -> Any:
    cur = obj
    for k in keys:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(k)
    return cur


def listing_condition(listing: Any) -> Optional[str]:
    """1 出品の condition を小文字で返す。取れない / Unknown は None (= 不明)。"""
    value = _get(listing, "condition", "value")
    if not isinstance(value, str):
        return None
    v = value.strip().lower()
    if not v or v == "unknown":
        return None
    return v


def is_new(condition: Optional[str]) -> bool:
    """新品として扱ってよいか。不明 (None) は従来どおり新品扱い。"""
    return condition is None or condition == NEW


def pick_listing(item: Any) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """item の offersV2.listings から使う出品と、その condition を返す。

    新品 (または condition 不明) の出品があればそれを優先する。新品が 1 件も
    無ければ先頭の出品 (Buy Box = 中古など) を返す。出品が無ければ (None, None)。
    """
    listings = _get(item, "offersV2", "listings")
    if not isinstance(listings, list):
        return None, None
    listings = [x for x in listings if isinstance(x, dict)]
    if not listings:
        return None, None
    for listing in listings:
        cond = listing_condition(listing)
        if is_new(cond):
            return listing, cond
    first = listings[0]
    return first, listing_condition(first)

