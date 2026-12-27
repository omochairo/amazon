"""体を動かす室内遊具のページ /indoor-play/ (navi-brain#218 T1 案 2)。

build_category_hubs.py から呼ばれ、hugo/data/features/indoor-play.json を作る。
テンプレートは hugo/layouts/partials/indoor_play_page.html (カードは xmas_card.html を共用)。

なぜこの形か (#218 の 11-27・12-09 のコメント):
  - 「室内遊び」は遊び方・施設を探す語で、買う語ではない。買う語は遊具の種類名
    (滑り台 室内・子どもトランポリン・ジャングルジム 室内)
  - 買う前に比べるのは年齢よりも、耐荷重・大きさ・折りたためるか。どれも遊具の種類ごとに
    そろえて見ないと比べられないので、節は年齢でなく種類で分ける

方針は xmas_page.py と同じ: 文章は作らない。数字・声・記事か Amazon の商品情報にある仕様だけを並べ、
無い項目は「—」にする (推測で埋めない)。
"""
from __future__ import annotations

import re
import statistics
import sys
import unicodedata
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hub_order  # noqa: E402
import table_labels  # noqa: E402
import xmas_page  # noqa: E402
from xmas_page import PlayType  # noqa: E402

PAGE_KEY = "indoor-play"
PAGE_URL = "/indoor-play/"
MAX_PER_KIND = 12
MIN_PER_KIND = 2      # 1 件では比べられない
MIN_ITEMS = 12        # ページ全体でこれに届かなければ出さない (#218 で決めた件数)

# 比較表の一言ラベル
TABLE_LABELS = (
    table_labels.PRICE,
    table_labels.Metric("耐荷重がいちばん大きい", lambda r: r["indoor"]["load_kg"]),
    table_labels.AGE,
)

# 遊具の種類。上から順に見て、最初に当たった種類にする。
#   - ソフトブロックの滑り台は「すべり台」より先 (布とウレタンの組み合わせ遊具で、比べる相手が違う)
#   - ファン・ジャンパーはタグに「トランポリン」が付くが、足をのせて跳ねるホッピングなので先に取る
# 表示の順は KIND_ORDER (検索される語の大きい順)。
KINDS: tuple[PlayType, ...] = (
    PlayType("soft", "🧽", "ソフトブロックの遊具",
             (r"ソフトブロック.*(?:アスレチック|滑り台|すべり台)|アスレチック.*ソフトブロック|積み木クッション",)),
    PlayType("bounce", "🐴", "またがる遊具・ホッピング",
             (r"(?<!メ)ロディ|rody|ボンボン|ホッピング|ポゴ|ファン・?ジャンパー|ゾインゴ",)),
    PlayType("trampoline", "🤸", "トランポリン", (r"トランポリン",)),
    PlayType("gym", "🛝", "ジャングルジム・すべり台",
             (r"ジャングルジム|ジャングルパーク|キッズパーク|すべり台|滑り台|スベリ台|室内ブランコ|鉄棒",)),
    # 検索の大きい買う語。記事が MIN_PER_KIND 本になった日から節が出る (段ボールハウスは別物)
    PlayType("ballpool", "🔵", "ボールプール・ボールハウス",
             (r"ボールプール|(?<!ン)(?<!段)ボールハウス",)),
)
KIND_ORDER = ("gym", "trampoline", "ballpool", "bounce", "soft")
_KIND_RE = tuple((k, re.compile("|".join(k.kw))) for k in KINDS)

# 遊具でない物: 人形・レール・ブロック玩具の「滑り台」、庭のプール、ボールだけ、手のひらサイズの跳ねるおもちゃ
_EXCLUDE_RE = re.compile(
    r"シルバニア|ドール|人形|フィギュア|ミニチュア|トミカ|プラレール|レール|ビー玉|ピタゴラ|コロコロ|スロープ"
    r"|gravitrax|グラヴィトラックス|追加パーツ|レゴ|lego|デュプロ|ニューブロック|アクションブロック"
    r"|ベビージム|プレイマット|(?<!ボール)プール|カラーボール(?!.{0,6}付)|ボールプール用|ペット|犬用|ジービーズ")


def _norm(s: Any) -> str:
    return unicodedata.normalize("NFKC", str(s or "")).lower()


def _product(raw: dict[str, Any]) -> dict[str, Any]:
    p = raw.get("product")
    return p if isinstance(p, dict) else {}


def kind_of(raw: dict[str, Any]) -> PlayType | None:
    """遊具の種類。遊具でなければ None。商品名とタグに当てる。"""
    product = _product(raw)
    name = _norm(product.get("name"))
    if _EXCLUDE_RE.search(name):
        return None
    tags = [t for t in (raw.get("tags") or []) if isinstance(t, str)]
    text = _norm(" ".join([name, *tags]))
    for kind, pat in _KIND_RE:
        if pat.search(text):
            return kind
    return None


# ---------------------------------------------------------------------------
# 仕様 (記事の technical_specs と、Amazon の商品名・特徴に書いてあるものだけ)
# ---------------------------------------------------------------------------

# 「耐荷重: 50kg」「耐荷重約120kg」「制限体重（耐荷重）: 70kg」「重量制限25kg」「最大体重 250 ポンドまで」。
# 語と数字のあいだに別の数字・句点をはさまない (隣の文の重さを読まない)
_LOAD_RE = re.compile(r"(?:耐荷重|制限体重|体重制限|重量制限|最大体重)[^0-9。、\n]{0,10}?(\d{2,3})\s*"
                      r"(kg|キログラム|キロ|ポンド)")
_LB_TO_KG = 0.45359237
_FOLD_RE = re.compile(r"折りたた|折り畳|おりたた|折畳")
_TATAMI_RE = re.compile(r"(?:1|一)畳(?:以内|以下|に収まる)")
_FOLD_NG_RE = re.compile(r"(?:折りたた|折り畳|おりたた|折畳)[^。、]{0,8}(?:でき(?:ない|ません)|不可|非対応|(?:た)?めません|(?:た)?めない)")


def _strings(raw: dict[str, Any], amazon_item: dict[str, Any] | None) -> list[str]:
    """仕様を読む文。記事の仕様を先に、Amazon の商品名・特徴を後に。"""
    out: list[str] = []
    specs = raw.get("technical_specs")
    if isinstance(specs, dict):
        out += [s for s in (specs.get("other") or []) if isinstance(s, str)]
    out.append(str(_product(raw).get("name_full") or ""))
    out += _features(amazon_item)
    return [unicodedata.normalize("NFKC", s).lower() for s in out if s]


def _features(amazon_item: dict[str, Any] | None) -> list[str]:
    return [f for f in ((amazon_item or {}).get("features") or []) if isinstance(f, str)]


def load_of(raw: dict[str, Any], amazon_item: dict[str, Any] | None = None) -> int | None:
    """耐荷重 (kg)。書いていなければ None。ポンドは kg に直して端数を切り捨てる (多めに言わない)。"""
    for s in _strings(raw, amazon_item):
        m = _LOAD_RE.search(s)
        if m:
            n = int(m.group(1))
            return int(n * _LB_TO_KG) if m.group(2) == "ポンド" else n
    return None


def foldable(raw: dict[str, Any], amazon_item: dict[str, Any] | None = None) -> bool:
    """折りたためると書いてあるか。書いていないことは「できない」とは限らない (表示は「—」)。"""
    texts = _strings(raw, amazon_item)
    return any(_FOLD_RE.search(s) for s in texts) and not any(_FOLD_NG_RE.search(s) for s in texts)


def size_of(raw: dict[str, Any], amazon_item: dict[str, Any] | None = None) -> str | None:
    """「幅90×奥行134×高さ70.5cm」。幅と奥行の両方が分かるものだけ (置けるかどうかは床の広さで決まる)。

    Amazon に「梱包サイズ」とある商品は、記事の寸法が箱の大きさのことがある (B089Y3VR2Q) ので読まない。
    """
    if any("梱包サイズ" in f for f in _features(amazon_item)):
        return None
    specs = raw.get("technical_specs")
    dims = specs.get("dimensions") if isinstance(specs, dict) else None
    if not isinstance(dims, dict):
        return None
    cm: dict[str, float] = {}
    for key in ("width", "depth", "height"):
        m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(mm|cm)\s*", _norm(dims.get(key)))
        if m:
            cm[key] = float(m.group(1)) / (10 if m.group(2) == "mm" else 1)
    if "width" not in cm or "depth" not in cm:
        return None
    parts = [f"{ja}{cm[k]:g}" for k, ja in (("width", "幅"), ("depth", "奥行"), ("height", "高さ")) if k in cm]
    return "×".join(parts) + "cm"


def _one_tatami(raw: dict[str, Any], amazon_item: dict[str, Any] | None) -> bool:
    return any(_TATAMI_RE.search(s) for s in _strings(raw, amazon_item))


# ---------------------------------------------------------------------------
# 選び方
# ---------------------------------------------------------------------------


def _feature_key(amazon_item: dict[str, Any] | None) -> str | None:
    """Amazon の特徴の文がまるごと同じ商品は、名前が違っても同じ商品の別出品とみなすためのキー。"""
    text = "".join(_norm(f) for f in _features(amazon_item))
    return text if len(text) >= 100 else None  # 短い定型文 (キャラクターの権利表記だけ等) では決めない


def select(records, raw_index: dict[str, dict[str, Any]], amazon_item_of) -> dict[str, list]:
    """{種類のキー: 商品 (知育スコアの高い順)}。

    ほかのページと違い、知育スコアの下限は置かない。大型の遊具は点の低い物が多く (12-21 の実データで
    20 件中 13 件が 3.8 未満)、下限を置くと耐荷重や大きさで比べる相手が消える。点は表にそのまま出す。
    """
    from build_category_hubs import _name_key, _same_product  # 循環 import を避けて呼ぶときに読む
    pool: dict[str, list] = {k: [] for k in KIND_ORDER}
    names: list[str] = []
    features: set[str] = set()
    ordered = sorted(records, key=lambda r: (hub_order.rank_key(r), r.asin))
    for rec in ordered:
        price = rec.best_price
        if rec.ivs_100 is None or not isinstance(price, (int, float)) or price <= 0:
            continue
        kind = kind_of(raw_index.get(rec.asin) or {})
        if kind is None:
            continue
        name, feat = _name_key(rec.name), _feature_key(amazon_item_of(rec.asin))
        if _same_product(name, names) or (feat is not None and feat in features):
            continue
        names.append(name)
        if feat is not None:
            features.add(feat)
        pool[kind.key].append(rec)
    return {k: v[:MAX_PER_KIND] for k, v in pool.items() if len(v) >= MIN_PER_KIND}


def _age_phrase(mm: int | None, page: dict[str, Any]) -> str | None:
    return None if mm is None else f"{_age_label(mm)}から遊べる"


def _age_label(mm: int) -> str:
    if mm < 12:
        return f"{mm}ヶ月"
    return f"{mm // 12}歳" if mm % 12 == 0 else f"{mm // 12}歳{mm % 12}ヶ月"


# ---------------------------------------------------------------------------
# よくある質問 (答えはこのページの数字か、公的な情報で出せるものだけ)
# ---------------------------------------------------------------------------


def _links(entries: list[dict[str, Any]]) -> list[dict[str, str]]:
    return [{"label": e["name"], "url": e["url_internal"]} for e in entries]


def _names(entries: list[dict[str, Any]]) -> str:
    return "・".join(e["name"] for e in entries)


def build_faq(entries: list[dict[str, Any]], *, stockout: int, when: str) -> list[dict[str, Any]]:
    faq: list[dict[str, Any]] = []
    n = len(entries)
    young = sorted((e for e in entries if e.get("age_min_months") is not None and e["age_min_months"] < 24),
                   key=lambda e: e["age_min_months"])
    if young:
        faq.append({
            "q": "1歳から使える室内遊具は？",
            "a": (f"このページの{n}件のうち、対象年齢が2歳より下から始まるのは{len(young)}件です。"
                  f"たとえば{_names(young[:3])}です。対象年齢は比較表に書いています。"),
            "links": _links(young[:3]),
        })
    known = [e for e in entries if e["indoor"]["load_kg"]]
    if len({e["indoor"]["load_kg"] for e in known}) >= 2:
        strong = sorted(known, key=lambda e: -e["indoor"]["load_kg"])
        low = strong[-1]
        faq.append({
            "q": "大人が一緒に乗っても大丈夫ですか？",
            "a": (f"耐荷重（制限体重）が分かる{len(known)}件では、いちばん大きいのは{strong[0]['name']}の"
                  f"{strong[0]['indoor']['load_kg']}kg、いちばん小さいのは{low['name']}の{low['indoor']['load_kg']}kgです。"
                  "数字が大きくても大人が使えるとは限らないので、説明書の対象者も確かめてください。"
                  "表が「—」の商品は、耐荷重を確認できていません。"),
        })
    fold = [e for e in entries if e["indoor"]["foldable"]]
    if fold:
        faq.append({
            "q": "使わないときに片付けられるものは？",
            "a": (f"このページの{n}件のうち、折りたためると書いてあるのは{len(fold)}件です。"
                  f"たとえば{_names(fold[:3])}です。"),
            "links": _links(fold[:3]),
        })
    prices = [int(e["best_price"]) for e in entries]
    med = int(round(statistics.median(prices) / 10.0) * 10)
    faq.append({
        "q": "予算はどのくらい必要ですか？",
        "a": (f"このページの{n}件の最安値は{min(prices):,}円〜{max(prices):,}円で、真ん中の値は約{med:,}円です。"
              "種類ごとの目安はページの先頭に書いています。"),
    })
    faq.append({
        "q": "いま品切れの心配はありますか？",
        "a": (f"{when}このページの{n}件のうち、直近30日に Amazon で在庫切れを観測したのは{stockout}件です。"
              + ("該当する商品には「在庫切れを観測」の印を付けています。" if stockout else "")
              + "在庫と配送日はリンク先で必ずご確認ください。"),
    })
    return faq


# ---------------------------------------------------------------------------
# ページ全体
# ---------------------------------------------------------------------------


def build_payload(records, raw_index: dict[str, dict[str, Any]], mm_index: dict[str, int], *,
                  generated_at: str, rank_days_threshold: int, prioritize=None, serialize=None,
                  extras_kwargs: dict[str, Any] | None = None, amazon_item_of=None) -> dict[str, Any]:
    """indoor-play.json の中身。MIN_ITEMS に届かなければ items は空 (テンプレートが noindex にする)。"""
    amazon_item_of = amazon_item_of or (lambda asin: None)
    picked = select(records, raw_index, amazon_item_of)
    total = sum(len(v) for v in picked.values())
    if total < MIN_ITEMS:
        return {"generated_at": generated_at, "type": PAGE_KEY, "label": "体を動かす室内遊具", "count": 0,
                "items": [], "skipped": f"too_few: {total} < {MIN_ITEMS}"}
    labels = {k.key: k for k in KINDS}
    entries: list[dict[str, Any]] = []
    kinds_out: list[dict[str, Any]] = []
    fetched: list[str] = []
    stockout = 0
    for key in KIND_ORDER:
        items = picked.get(key)
        if not items:
            continue
        kind = labels[key]
        if prioritize is not None:
            items = prioritize(items)
        per, extra = xmas_page.build_page_extras(
            items, raw_index, {"label": kind.label, "lo": 36, "hi": 143}, mm_index,
            rank_days_threshold=rank_days_threshold, generated_at=generated_at, type_of=kind_of,
            scope="このページ", age_phrase=_age_phrase, **(extras_kwargs or {}))
        stockout += extra["stockout_count"]
        if extra.get("price_fetched_at"):
            fetched.append(extra["price_fetched_at"])
        for idx, rec in enumerate(items, start=1):
            entry = serialize(rec, idx)
            if entry.get("age_min_months") is None:
                entry["age_min_months"] = mm_index.get(rec.asin)
            raw, item = raw_index.get(rec.asin) or {}, amazon_item_of(rec.asin)
            entry["xmas"] = per.get(rec.asin) or {}
            entry["kind"] = key
            entry["indoor"] = {"load_kg": load_of(raw, item),
                               "size": size_of(raw, item) or ("1畳に収まる" if _one_tatami(raw, item) else None),
                               "foldable": foldable(raw, item)}
            entries.append(entry)
        table_labels.add_labels(entries[-len(items):], TABLE_LABELS)
        kinds_out.append({"key": key, "emoji": kind.emoji, "label": kind.label, "count": len(items),
                          "median_price": extra["median_price"], "price_min": extra["price_min"],
                          "price_max": extra["price_max"]})
    parsed = [f for f in fetched if xmas_page._parse_ts(f) is not None]
    price_fetched_at = max(parsed, key=xmas_page._parse_ts) if parsed else generated_at
    when = ""
    dt = xmas_page._parse_ts(price_fetched_at)
    if dt:
        j = dt.astimezone(xmas_page._JST)
        when = f"{j.month}月{j.day}日{j.hour}時の価格の記録で、"
    return {
        "generated_at": generated_at,
        "type": PAGE_KEY,
        "label": "体を動かす室内遊具",
        "count": len(entries),
        "items": entries,
        "indoor_page": {
            "kinds": kinds_out,
            "price_fetched_at": price_fetched_at,
            "stockout_count": stockout,
            "load_known": sum(1 for e in entries if e["indoor"]["load_kg"]),
            "faq": build_faq(entries, stockout=stockout, when=when),
        },
    }
