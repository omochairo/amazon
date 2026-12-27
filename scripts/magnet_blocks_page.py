"""マグネットブロックの比較ページ /magnet-blocks/ (navi-brain#218)。

build_category_hubs.py から呼ばれ、hugo/data/features/magnet-blocks.json を作る。
テンプレートは hugo/layouts/partials/magnet_blocks_page.html (カードは xmas_card.html を共用)。

なぜこの形か:
  - 買い足し・買い替えで困るのは「手持ちとつながるか」と「何ピースで何円か」。前者は磁石の入り方・
    ピースの形で決まるので、節は年齢でなく形で分ける
  - 形は商品名からは分からないことが多い (同じ Jasonwell でも 42・133 ピースは骨組み、65・108 ピースは板)。
    名前で決まらない商品は、商品画像で確かめた ASIN だけを _BY_ASIN に書き、書いていない物は載せない

方針は indoor_play_page.py と同じ: 文章は作らない。無い項目は「—」にする (推測で埋めない)。
"""
from __future__ import annotations

import re
import statistics
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hub_order  # noqa: E402
import table_labels  # noqa: E402
import xmas_page  # noqa: E402
from brand_normalizer import normalize as normalize_brand  # noqa: E402
from indoor_play_page import _age_phrase, _feature_key, _links, _names, _norm, _product  # noqa: E402
from xmas_page import PlayType  # noqa: E402

PAGE_KEY = "magnet-blocks"
PAGE_URL = "/magnet-blocks/"
LABEL = "マグネットブロック"
# 形ごとの上限。全部並べると 80 件を超えて長くなるので、比べる相手の多い板・骨組み・ピタゴラスを厚くする
MAX_PER_KIND = {"panel": 8, "frame": 8, "pythagoras": 8, "cube": 6, "stick": 5, "wood": 5}
MAX_PER_BRAND = 3     # 1 社だけの節にしない (足りなければ外した分を戻す)
MIN_PER_KIND = 2
MIN_ITEMS = 12

# 比較表の一言ラベル。ミニはピースが小さいので、1 ピースの値段では薦めない
TABLE_LABELS = (
    table_labels.PRICE,
    table_labels.Metric("1ピースがいちばん安い", lambda r: r["magnet"]["unit_price"], lowest=True,
                        skip=lambda r: r["magnet"]["mini"] or table_labels.stocked_out(r)),
    table_labels.Metric("ピース数がいちばん多い", lambda r: r["magnet"]["pieces"]),
    table_labels.AGE,
)

# 表示の順。名前 (商品名) に当てる語は、ブランドで形が 1 つに決まるものだけ。
KINDS: tuple[PlayType, ...] = (
    PlayType("panel", "🟦", "透明な板の形", (r"マグビルド|connetix|コネティックス|マグナ・?タイル|magna-?tiles",)),
    PlayType("frame", "🔺", "骨組みの形", (r"マグ・?フォーマー|magformers",)),
    PlayType("pythagoras", "🏠", "ピタゴラス", (r"ピタゴラス(?!イッチ)",)),
    PlayType("cube", "🧊", "立方体", (r"マジキューブ|magicube|ピタコロ",)),
    PlayType("stick", "🦴", "棒と玉", (r"スマートマックス|smartmax|ジオマグ|ゲオマグ|geomag",)),
    PlayType("wood", "🪵", "木のブロック", (r"tegu|テグ(?=ポケット|\d|\s|$)",)),
)
# 「手持ちとつながるか」。メーカーの公式ページに書いてあることだけ (2026-12-21 に確認)。
# 公式に書いていない組み合わせは「確認できていない」と書き、つながる・つながらないを言わない。
CONNECT: dict[str, tuple[str, tuple[tuple[str, str], ...]]] = {
    "panel": ("PicassoTiles は Magna-Tiles・CONNETIX などの主な板形ブランドとつながると案内しています。CONNETIX も多くの主な"
              "ブランドと使えるとしたうえで、他社製とのつながりは弱く感じることがあると説明しています。ほかのブランドは、"
              "他社製とつながるという公式の説明を確認できていません。「ミニ」とある商品は、ピースの大きさが標準と違います。",
              (("PicassoTiles 公式", "https://www.picassotiles.com/"),
               ("CONNETIX 公式の質問集", "https://connetixtiles.com/faqs"))),
    "frame": ("マグ・フォーマーが他社製とつながるという公式の説明は、確認できていません。形が似た他社製を買い足すときは、"
              "販売ページで対応するブランドを確かめてください。", ()),
    "pythagoras": ("「ピタゴラス」シリーズ同士は一緒に遊べると、メーカーのピープルが案内しています。他社製とつながるという"
                   "公式の説明は、確認できていません。",
                   (("ピープル公式", "https://www.people-kk.co.jp/products/pythagoras-1saichiku"),)),
    "cube": ("立方体はブランドごとに大きさと磁石の入り方が違います。違うブランド同士がつながるという公式の説明は、"
             "確認できていません。", ()),
    "stick": ("スマートマックスは、すべてのセットが互いにつながると案内しています。スマートマックスとゲオマグがつながるという"
              "公式の説明は、確認できていません。",
              (("SmartMax 公式", "https://smartmax.eu/en/blog/What-to-look-for-when-buying-Holiday-gifts-for-toddlers"),)),
    "wood": ("Tegu（テグ）は、ほかのすべての Tegu の磁石入りブロックとつながると案内しています。",
             (("Tegu 公式", "https://tegu.com/collections/planes-trains-cars/products/"
                          "tegu-stunt-team-magnetic-wooden-block-set-daredevil"),)),
}
KIND_ORDER = tuple(k.key for k in KINDS)
_BY_KEY = {k.key: k for k in KINDS}
# Geomag の Magicube は立方体なので「棒と玉」より先に見る
_KIND_RE = tuple((k, re.compile("|".join(k.kw))) for k in KINDS)

# 名前では形が決まらない商品。2026-12-21 に商品画像で確かめた。
_BY_ASIN: dict[str, str] = {
    **dict.fromkeys((
        "B089W6WFWZ", "B089W3M9DD",                              # Jasonwell 108 / 65
        "B0B2QQL3MW", "B0DXVBMFGQ", "B0CM6CXZ1M", "B0FL2D665R",  # Gemmicc / Yoothi / RiZKiZ / ミニ 60
        "B00AU56C5W", "B00APVXSM6", "B09PB9T6YG", "B09PB9R53P", "B07V9ZZ29H",  # PicassoTiles 100/60/353/333/70
        "B01C9AP64I",
    ), "panel"),
    **dict.fromkeys((
        "B07KQ4CLST", "B07GJFY6Q4",                              # Jasonwell 42 / 133
        "B07GCYY4M6", "B07VC6NCPS", "B07VFGT3W3", "B08HQ1P319",  # HannaBlock / MAGBLOCK / JapaFengBao / FlyCreat
    ), "frame"),
    **dict.fromkeys((
        "B0GLX274WW", "B0G5K9LBHT", "B0G4R5HP8S",                # マイクラ風の立方体
        "B0FF1KW4SP", "B0FF1YFDTC", "B0BZLHJKFN", "B0DT9CMSDR",
        "B095J52TNG", "B08P96V8XQ",                              # PicassoTiles の立方体
        "B07KYZ9KP1",                                            # Geomag Magicube 昆虫 (名前が「マジックキューブ」。同名の六面パズルがある)
    ), "cube"),
}

# 本体でない物: 形を 1 種類だけ足す買い足し用・交換用のボール・本・磁石を使わないブロック
_EXCLUDE_RE = re.compile(
    r"ひし形|三角形|四角形|五角形|六角形|正方形|長方形|車輪パーツ|拡張|交換用|ボールパック|idea ?book|アイデアブック"
    r"|ハリネズミ|レースカー|お絵描き|おえかき|ボード|ホイール|シェイプ|ジオメトリパック")

_PIECES_RE = re.compile(r"(?<![\d.])(\d{1,3})\s*(?:ピース|pcs?(?![a-z])|パーツ|個入り|個(?=[\s)）\]］、。]|セット|$)|キューブ|点セット|-?piece)")
# 記事の仕様の「8種40パーツ入り」「150ピース入り」。「光るブロック3個付き」のような付属の数は読まない
_PIECES_SPEC_RE = re.compile(r"(?<![\d.])(\d{1,3})\s*(?:ピース|パーツ|キューブ|pcs)")


def kind_of(raw: dict[str, Any], asin: str | None = None) -> PlayType | None:
    """ブロックの形。マグネットブロックでない・形を確かめていない物は None。"""
    product = _product(raw)
    name = _norm(product.get("name"))
    key = _BY_ASIN.get(asin or str(product.get("asin") or ""))
    if key:
        return _BY_KEY[key]
    if _EXCLUDE_RE.search(name):
        return None
    hits = [k for k, pat in _KIND_RE if pat.search(name)]
    return hits[0] if hits else None


# 記事の仕様の数が、メーカー公式の数 (Tegu Daredevil は 8) と合わない商品。数を出さない
_PIECES_UNSURE = frozenset({"B00U0SXNP6"})


def pieces_of(raw: dict[str, Any], amazon_item: dict[str, Any] | None = None) -> int | None:
    """ピース数。商品名 → 記事の仕様の順に、書いてあるものだけ。"""
    product = _product(raw)
    if product.get("asin") in _PIECES_UNSURE:
        return None
    for s in (product.get("name"), product.get("name_full"), (amazon_item or {}).get("title")):
        m = _PIECES_RE.search(_norm(s))
        if m and int(m.group(1)) >= 6:
            return int(m.group(1))
    specs = raw.get("technical_specs")
    for s in ((specs.get("other") if isinstance(specs, dict) else None) or []):
        m = _PIECES_SPEC_RE.search(_norm(s)) if isinstance(s, str) else None
        if m and int(m.group(1)) >= 6:
            return int(m.group(1))
    return None


def is_mini(raw: dict[str, Any]) -> bool:
    """標準より小さいピースの商品 (同じ板の形でも辺の長さが合わない)。"""
    return bool(re.search(r"ミニ", _norm(_product(raw).get("name"))))


def select(records, raw_index: dict[str, dict[str, Any]], amazon_item_of) -> dict[str, list]:
    """{形のキー: 商品 (知育スコアの高い順)}。

    別出品は「名前がまったく同じ」か「Amazon の特徴の文が同じ」だけで外す。ほかのページの _same_product
    (片方の名前がもう片方に含まれる) は、ピース数違い・「ボールコースター」と「ボールコースターサウンド」のような
    別商品を消してしまうので使わない。知育スコアの下限も置かない (indoor_play_page.select と同じ理由)。
    """
    from build_category_hubs import _name_key
    pool: dict[str, list] = {k: [] for k in KIND_ORDER}
    seen: set[str] = set()
    for rec in sorted(records, key=lambda r: (hub_order.rank_key(r), r.asin)):
        price = rec.best_price
        if rec.ivs_100 is None or not isinstance(price, (int, float)) or price <= 0:
            continue
        raw = raw_index.get(rec.asin) or {}
        kind = kind_of(raw, rec.asin)
        if kind is None:
            continue
        item = amazon_item_of(rec.asin)
        feat, n = _feature_key(item), pieces_of(raw, item)
        keys = {f"n:{_name_key(rec.name)}"} | ({f"f:{feat}:{n}"} if feat else set())
        if keys & seen:
            continue
        seen |= keys
        pool[kind.key].append(rec)
    return {k: _cap(v, raw_index, MAX_PER_KIND[k]) for k, v in pool.items() if len(v) >= MIN_PER_KIND}


def _maker(raw: dict[str, Any]) -> str:
    """メーカーの上限に使う名前。マグ・フォーマーは販売元 (ボーネルンド) とブランド名の両方で書かれている。"""
    p = _product(raw)
    if re.search(r"マグ・?フォーマー|magformers", _norm(p.get("name"))):
        return "magformers"
    # 「KitWell (キットウェル)」「キットウェル」のように表記が割れるので、分かるメーカーは商品名でまとめる
    if "マグビルド" in _norm(p.get("name")):
        return "kitwell"
    if re.search(r"picasso ?tiles|ピカソタイル", _norm(p.get("name"))):
        return "picassotiles"
    brand = str(p.get("brand") or "")
    hit = normalize_brand(brand)
    # 辞書に無いブランドの canonical は全部「ノーブランド」になるので、書いてある名前で分ける
    return _norm(brand if hit.match_type == "unknown" else hit.canonical)


def _cap(items: list, raw_index: dict[str, dict[str, Any]], limit: int) -> list:
    used: dict[str, int] = {}
    keep, held = [], []
    for rec in items:
        maker = _maker(raw_index.get(rec.asin) or {})
        if used.get(maker, 0) < MAX_PER_BRAND:
            used[maker] = used.get(maker, 0) + 1
            keep.append(rec)
        else:
            held.append(rec)
    chosen = {r.asin for r in (keep + held)[:limit]} if len(keep) < limit else {r.asin for r in keep[:limit]}
    return [r for r in items if r.asin in chosen]


def build_faq(entries: list[dict[str, Any]], *, stockout: int, when: str) -> list[dict[str, Any]]:
    n = len(entries)
    faq: list[dict[str, Any]] = []
    young = sorted((e for e in entries if e.get("age_min_months") is not None and e["age_min_months"] < 36),
                   key=lambda e: e["age_min_months"])
    if young:
        faq.append({
            "q": "1歳・2歳から使えるマグネットブロックは？",
            "a": (f"このページの{n}件のうち、対象年齢が3歳より下から始まるのは{len(young)}件です。"
                  f"たとえば{_names(young[:3])}です。対象年齢より小さい子には使わせないでください。"),
            "links": _links(young[:3]),
        })
    unit = sorted((e for e in entries if e["magnet"]["unit_price"]), key=lambda e: e["magnet"]["unit_price"])
    if len(unit) >= 2:
        lo, hi = unit[0], unit[-1]
        faq.append({
            "q": "1ピースあたりでは、どのくらい差がありますか？",
            "a": (f"ピース数が分かる{len(unit)}件では、1ピースあたり約{lo['magnet']['unit_price']:,}円"
                  f"（{lo['name']}）から約{hi['magnet']['unit_price']:,}円（{hi['name']}）まで差があります。"
                  "ピースの大きさや、磁石の入っていない部品の数が違うので、同じ形の中で比べてください。"),
        })
    prices = [int(e["best_price"]) for e in entries]
    med = int(round(statistics.median(prices) / 10.0) * 10)
    faq.append({
        "q": "予算はどのくらい必要ですか？",
        "a": (f"このページの{n}件の最安値は{min(prices):,}円〜{max(prices):,}円で、真ん中の値は約{med:,}円です。"
              "形ごとの目安はページの先頭に書いています。"),
    })
    faq.append({
        "q": "いま品切れの心配はありますか？",
        "a": (f"{when}このページの{n}件のうち、直近30日に Amazon で在庫切れを観測したのは{stockout}件です。"
              + ("該当する商品には「在庫切れを観測」の印を付けています。" if stockout else "")
              + "在庫と配送日はリンク先で必ずご確認ください。"),
    })
    return faq


def build_payload(records, raw_index: dict[str, dict[str, Any]], mm_index: dict[str, int], *,
                  generated_at: str, rank_days_threshold: int, prioritize=None, serialize=None,
                  extras_kwargs: dict[str, Any] | None = None, amazon_item_of=None) -> dict[str, Any]:
    """magnet-blocks.json の中身。MIN_ITEMS に届かなければ items は空 (テンプレートが noindex にする)。"""
    amazon_item_of = amazon_item_of or (lambda asin: None)
    picked = select(records, raw_index, amazon_item_of)
    total = sum(len(v) for v in picked.values())
    if total < MIN_ITEMS:
        return {"generated_at": generated_at, "type": PAGE_KEY, "label": LABEL, "count": 0,
                "items": [], "skipped": f"too_few: {total} < {MIN_ITEMS}"}
    entries: list[dict[str, Any]] = []
    kinds_out: list[dict[str, Any]] = []
    fetched: list[str] = []
    stockout = 0
    for kind in KINDS:
        items = picked.get(kind.key)
        if not items:
            continue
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
            raw = raw_index.get(rec.asin) or {}
            n = pieces_of(raw, amazon_item_of(rec.asin))
            entry["xmas"] = per.get(rec.asin) or {}
            entry["kind"] = kind.key
            entry["magnet"] = {"pieces": n, "mini": is_mini(raw),
                               "unit_price": round(entry["best_price"] / n) if n and entry.get("best_price") else None}
            entries.append(entry)
        table_labels.add_labels(entries[-len(items):], TABLE_LABELS)
        kinds_out.append({"key": kind.key, "emoji": kind.emoji, "label": kind.label, "count": len(items),
                          "connect": CONNECT[kind.key][0],
                          "sources": [{"label": a, "url": u} for a, u in CONNECT[kind.key][1]],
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
        "generated_at": generated_at, "type": PAGE_KEY, "label": LABEL, "count": len(entries), "items": entries,
        "magnet_page": {"kinds": kinds_out, "price_fetched_at": price_fetched_at, "stockout_count": stockout,
                        "faq": build_faq(entries, stockout=stockout, when=when)},
    }
