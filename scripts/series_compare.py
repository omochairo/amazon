"""シリーズの型違いを比べるページ (navi-brain#211 R2〜R6。K の決定 2026-12-07)。

なぜ: 「ことばずかん プレミアム 違い」のような、同じシリーズの型違いを比べる検索語は、
キャラクター別ハブ (199 本を束ねる広いページ) にも 1 商品の記事にも当たらず、商品記事が
3 本に割れて順位 4〜11 で止まっていた。キャラハブがすでに表示の過半を取っている語
(たまごっち) には作らない。作る条件と撤退の条件は #211 の R2・R5。

ページの中身 (R4):
- 冒頭の分かれ目と「どれを選ぶ」(比べる商品すべてに割り当てる)
- 違いの表。全部の商品で同じ値の列は出さない。年齢・価格・スコアはビルド時の値、
  そのほかの列 (構成・中身など) は書き手が記事の事実から書き、検査を通したもの
- どの型でも変わらない点・高い型を選ぶ境目・向かない人・FAQ
- 価格は本文に書かない (ビルド時に表で描く)。体験 (大きさ・音・子どもの反応) は書かない

載せる商品は、設定の ``models`` (Amazon の商品名に当てる語) で型を決めた記事だけ。
同じ型に当たる記事が 2 本以上あれば点数の高い 1 本だけ (同じ商品の別出品)。
販売中が 2 型を下回る・文章が無い・検査に落ちた日は items を空にする
(is_empty_feature で noindex・sitemap から外れる)。

使い方:
    python scripts/series_compare.py prompt cmp-kotobazukan > prompt.txt   # 書き手への依頼文
    python scripts/series_compare.py gate cmp-kotobazukan                   # data/series_compare/<key>.json の検査
build_category_hubs.run() が build_pages() を呼び、hugo/data/features/<key>.json を書く。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

NARRATIVE_DIR = Path("data/series_compare")
MIN_IN_STOCK = 2
LEAD_MIN, LEAD_MAX = 80, 300
WHY_MIN = 30
AXES_MIN = 2          # 年齢・価格・スコアのほかに、違いのある列がこれだけ要る
SIMILAR_MAX = 0.5

# key は feature_type (hugo/content/<slug>.md の params.feature_type)。"cmp-" で始める。
SERIES_COMPARE: dict[str, dict[str, Any]] = {
    "cmp-kotobazukan": {
        "label": "アンパンマン ことばずかん",
        "url": "/kotobazukan-hikaku/",
        # 型: Amazon の商品名 (per_asin の item.title。無ければ記事の name_full) に当てる語。
        # 上から順に当て、最初に当たった型にする (セットの名前にも Premium が入るので先に当てる)
        "models": [
            {"label": "Premium & ものしりずかん 大集合セット", "pattern": r"ものしりずかん"},
            {"label": "15周年記念BOX", "pattern": r"15周年"},
            {"label": "ことばずかん3000", "pattern": r"ことばずかん\s*3000"},
            {"label": "ことばずかんPremium", "pattern": r"ことばずかん\s*premium"},
        ],
        "require": r"ことばずかん",
        # 本体ではない物 (保護フィルム・ケースなど) と互換品は型に当てない
        "exclude": r"互換|フィルム|ケース|カバー|シール|ステッカー|収納",
        "hub": {"url": "/anpanman-toys/", "label": "アンパンマンのおもちゃの選び方", "series": "ことばずかん"},
    },
}

_ASIN_RE = re.compile(r"\bB0[0-9A-Z]{8}\b")


def _norm(s: Any) -> str:
    return unicodedata.normalize("NFKC", str(s or "")).casefold()


def _full_name(asin: str, raw: dict[str, Any], per_asin_dir: Path) -> str:
    import ip_hubs
    item = ip_hubs._amazon_item(per_asin_dir, asin) or {}
    p = raw.get("product") or {}
    return " ".join(str(x) for x in (item.get("title"), p.get("name_full"), p.get("name")) if x)


def model_of(text: str, cfg: dict[str, Any]) -> str | None:
    t = _norm(text)
    if cfg.get("require") and not re.search(_norm(cfg["require"]), t):
        return None
    if cfg.get("exclude") and re.search(_norm(cfg["exclude"]), t):
        return None
    for m in cfg["models"]:
        if re.search(_norm(m["pattern"]), t):
            return m["label"]
    return None


def select_models(key: str, records, raw_index, *, per_asin_dir: Path) -> list[tuple[str, Any]]:
    """``[(型の名前, record)]`` を設定の型の順で返す。同じ型の別出品は点数の高い 1 本だけ。"""
    cfg = SERIES_COMPARE[key]
    best: dict[str, Any] = {}
    for r in records:
        raw = raw_index.get(r.asin)
        if not raw:
            continue
        label = model_of(_full_name(r.asin, raw, per_asin_dir), cfg)
        if label is None:
            continue
        cur = best.get(label)
        if cur is None or (r.ivs_score or 0) > (cur.ivs_score or 0):
            best[label] = r
    return [(m["label"], best[m["label"]]) for m in cfg["models"] if m["label"] in best]


def _in_stock(rec) -> bool:
    """最安値の店で買えるか。availability は Amazon の在庫の文言なので、最安値が楽天・Yahoo のときは見ない
    (Amazon が品切れでも、ほかの店の価格で best_price が付いている)。"""
    import price_overlay
    if not rec.best_price:
        return False
    if rec.best_platform not in (None, "", "Amazon"):
        return True
    return not price_overlay.is_explicitly_unavailable(rec.availability)


# --------------------------------------------------------------------------
# 文章の検査
def _grams(text: str) -> set[str]:
    t = re.sub(r"\s+", "", text)
    return {t[i:i + 3] for i in range(max(0, len(t) - 2))}


def _jaccard(a: str, b: str) -> float:
    ga, gb = _grams(a), _grams(b)
    return len(ga & gb) / len(ga | gb) if ga and gb else 0.0


def _texts(n: dict[str, Any]) -> list[str]:
    out = [str(n.get("lead") or ""), str(n.get("upgrade") or "")]
    for c in n.get("choose") or []:
        out += [str(c.get("when") or ""), str(c.get("why") or "")]
    for ax in n.get("axes") or []:
        out.append(str(ax.get("label") or ""))
        out += [str(v) for v in (ax.get("values") or {}).values()]
    out += [str(x) for x in n.get("same_points") or []]
    out += [str(x) for x in n.get("not_for") or []]
    for f in n.get("faq") or []:
        out += [str(f.get("q") or ""), str(f.get("a") or "")]
    return out


def _is_str(v: Any) -> bool:
    return isinstance(v, str) and bool(v.strip())


def _shape_errors(n: dict[str, Any]) -> list[str]:
    errs: list[str] = []
    for f in ("lead", "upgrade"):
        if not isinstance(n.get(f), str):
            errs.append(f"{f} must be a string")
    for i, c in enumerate(n.get("choose") if isinstance(n.get("choose"), list) else [None]):
        if not isinstance(c, dict) or not all(_is_str(c.get(k)) for k in ("asin", "when", "why")):
            errs.append(f"choose[{i}] must have asin, when, why strings")
    for i, ax in enumerate(n.get("axes") if isinstance(n.get("axes"), list) else [None]):
        if not isinstance(ax, dict) or not _is_str(ax.get("label")) or not isinstance(ax.get("values"), dict)                 or not all(isinstance(v, str) for v in ax["values"].values()):
            errs.append(f"axes[{i}] must have label and values of strings")
    for f in ("same_points", "not_for"):
        v = n.get(f)
        if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
            errs.append(f"{f} must be a list of strings")
    for i, q in enumerate(n.get("faq") if isinstance(n.get("faq"), list) else [None]):
        if not isinstance(q, dict) or not _is_str(q.get("q")) or not _is_str(q.get("a")):
            errs.append(f"faq[{i}] must have q and a strings")
    return errs


def validate(n: Any, asins: list[str], names: list[str]) -> list[str]:
    """違反の一覧 (空なら合格)。asins はページに載る商品 (型の順)。"""
    import ip_hubs as h
    if not isinstance(n, dict):
        return ["not an object"]
    shape = _shape_errors(n)
    if shape:
        return shape  # 形が崩れていると以降の検査も表示も読めない (ビルドを落とさない)
    errs: list[str] = []
    lead = n.get("lead")
    if not isinstance(lead, str) or not (LEAD_MIN <= len(lead) <= LEAD_MAX):
        errs.append(f"lead must be {LEAD_MIN}-{LEAD_MAX} chars")
    choose = n.get("choose")
    if not isinstance(choose, list):
        return errs + ["choose must be a list"]
    got = [str((c or {}).get("asin") or "") for c in choose if isinstance(c, dict)]
    if sorted(got) != sorted(asins):
        errs.append(f"choose must assign every product exactly once: {got} vs {asins}")
    for i, c in enumerate(choose):
        if not isinstance(c, dict) or not str(c.get("when") or "").strip():
            errs.append(f"choose[{i}] when is empty")
        elif len(str(c.get("why") or "")) < WHY_MIN:
            errs.append(f"choose[{i}] why shorter than {WHY_MIN}")
    whens = [str((c or {}).get("when") or "") for c in choose if isinstance(c, dict)]
    for i in range(len(whens)):
        for j in range(i + 1, len(whens)):
            if _jaccard(whens[i], whens[j]) >= SIMILAR_MAX:
                errs.append(f"choose[{i}] and choose[{j}] 'when' too similar")
    axes = n.get("axes")
    if not isinstance(axes, list):
        errs.append("axes must be a list")
        axes = []
    diff_axes = 0
    for i, ax in enumerate(axes):
        vals = (ax or {}).get("values") if isinstance(ax, dict) else None
        if not isinstance(vals, dict) or not str(ax.get("label") or "").strip():
            errs.append(f"axes[{i}] must have label and values")
            continue
        if sorted(vals) != sorted(asins) or any(not str(v).strip() for v in vals.values()):
            errs.append(f"axes[{i}] '{ax.get('label')}' must have a value for every product")
            continue
        if len({_norm(v) for v in vals.values()}) > 1:
            diff_axes += 1
    if diff_axes < AXES_MIN:
        errs.append(f"only {diff_axes} axes differ between products (need {AXES_MIN})")
    for field in ("same_points", "not_for"):
        v = n.get(field)
        if not isinstance(v, list) or not v or any(not isinstance(x, str) or not x.strip() for x in v):
            errs.append(f"{field} must be a non-empty list of strings")
    if not isinstance(n.get("upgrade"), str) or not n["upgrade"].strip():
        errs.append("upgrade must be a string")
    faq = n.get("faq")
    if not isinstance(faq, list) or not (2 <= len(faq) <= 5) or any(
            not isinstance(f, dict) or not str(f.get("q") or "").strip() or not str(f.get("a") or "").strip()
            for f in faq):
        errs.append("faq must have 2-5 q/a")
    allowed = {unicodedata.normalize("NFKC", m) for nm in names for m in h._NUM_RE.findall(nm)}
    for t in _texts(n):
        if _ASIN_RE.search(t):
            errs.append(f"raw ASIN in text: {t[:40]}")
        norm = unicodedata.normalize("NFKC", t).casefold()
        if h._YEN_RE.search(norm):
            errs.append(f"price amount in text: {t[:40]}")
        for w in h._HYPE:
            if w.casefold() in norm:
                errs.append(f"hype word '{w}': {t[:40]}")
        for w in h._PRICE_WORDS:
            if w in norm:
                errs.append(f"price-movement word '{w}': {t[:40]}")
        for m in h._NUM_RE.finditer(norm):
            num = m.group(0)
            if h._AGE_TAIL_RE.match(norm, m.end()) or h._AGE_RANGE_RE.match(norm, m.end()):
                continue
            if num not in allowed:
                errs.append(f"number '{num}' not from ages or product names: {t[:40]}")
    return errs


# --------------------------------------------------------------------------
# ページのデータ
def _entry(label: str, rec, mm: int | None) -> dict[str, Any]:
    return {
        "asin": rec.asin,
        "model": label,
        "name": rec.name,
        "url_internal": f"/products/{rec.asin.lower()}/",
        "image": rec.image,
        "ivs_100": rec.ivs_100,
        "best_price": rec.best_price or None,
        "best_platform": rec.best_platform,
        "amazon_url": rec.amazon_url,
        "age_min_months": rec.age_min_months if rec.age_min_months is not None else mm,
        "in_stock": _in_stock(rec),
    }


def build_payload(key: str, records, raw_index, mm_index, *, per_asin_dir: Path,
                  generated_at: str, narrative_dir: Path = NARRATIVE_DIR) -> dict[str, Any]:
    cfg = SERIES_COMPARE[key]
    picked = select_models(key, records, raw_index, per_asin_dir=per_asin_dir)
    entries = [_entry(label, r, mm_index.get(r.asin)) for label, r in picked]
    base = {"generated_at": generated_at, "type": key, "label": cfg["label"], "count": 0, "items": []}
    in_stock = sum(1 for e in entries if e["in_stock"])
    if in_stock < MIN_IN_STOCK:
        return {**base, "skipped": f"in_stock {in_stock} < {MIN_IN_STOCK}"}
    try:
        n = json.loads((narrative_dir / f"{key}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {**base, "skipped": "no narrative"}
    asins = [e["asin"] for e in entries]
    try:
        errs = validate(n, asins, [e["model"] for e in entries] + [e["name"] or "" for e in entries])
    except Exception as e:  # noqa: BLE001 — 検査の想定外の失敗でも配信ビルドは止めない (ページを空にする)
        errs = [f"validate crashed: {e!r}"]
    if errs:
        return {**base, "skipped": "narrative failed: " + "; ".join(errs[:5])}
    by = {e["asin"]: e for e in entries}
    # 違いの表。年齢・価格・スコアはビルド時の値。全部同じ値の列は出さない (R4)
    columns: list[dict[str, Any]] = []
    ages = [e["age_min_months"] for e in entries]
    if len(set(ages)) > 1:
        columns.append({"label": "対象年齢", "kind": "age", "values": ages})
    for ax in n["axes"]:
        vals = [str(ax["values"][a]).strip() for a in asins]
        if len({_norm(v) for v in vals}) > 1:
            columns.append({"label": str(ax["label"]).strip(), "kind": "text", "values": vals})
    choose = [{**by[c["asin"]], "when": c["when"].strip(), "why": c["why"].strip()}
              for c in n["choose"] if c["asin"] in by]
    return {
        **base,
        "count": len(entries),
        "items": entries,
        "compare_page": {
            "hub": cfg.get("hub"),
            "lead": n["lead"].strip(),
            "choose": choose,
            "columns": columns,
            "same_points": [x.strip() for x in n["same_points"]],
            "upgrade": n["upgrade"].strip(),
            "not_for": [x.strip() for x in n["not_for"]],
            "faq": [{"q": f["q"].strip(), "a": f["a"].strip()} for f in n["faq"]],
        },
    }


def build_pages(records, raw_index, mm_index, out_hugo: Path, *, per_asin_dir: Path,
                generated_at: str, counts: dict[str, int] | None = None, log=None,
                narrative_dir: Path = NARRATIVE_DIR) -> None:
    for key in SERIES_COMPARE:
        payload = build_payload(key, records, raw_index, mm_index, per_asin_dir=per_asin_dir,
                                generated_at=generated_at, narrative_dir=narrative_dir)
        (out_hugo / f"{key}.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if counts is not None:
            counts[key] = payload["count"]
        if log is not None:
            if payload.get("skipped"):
                log.warning("%s: not built (%s)", key, payload["skipped"])
            else:
                log.info("%s: %d models", key, payload["count"])


def compare_url_for(name_full: str) -> dict[str, str] | None:
    """商品名がどれかの比較ページの型に当たれば ``{"url", "label"}`` (記事ページ・ハブからのリンク用)。"""
    for cfg in SERIES_COMPARE.values():
        if model_of(name_full, cfg):
            return {"url": cfg["url"], "label": cfg["label"]}
    return None


# --------------------------------------------------------------------------
PROMPT_HEAD = """あなたは知育玩具の比較サイト「おもちゃいろ 知育玩具比較ナビ」の編集者です。
「{label}」の型違いを比べるページの文章を書きます。読者は「どの型を買えばいいか」で迷っている親です。
下の【事実】(各商品の記事から取った、出典を確かめた事実) だけを使って書いてください。

ルール (守らないと自動検査で全部捨てられます):
- 【事実】に無いことは書かない。発売年・人気・他社の評判・体験 (大きさの感覚・音・子どもの反応) は書かない
- 金額・「最安」「値下がり」は書かない (価格はページが表で出す)。「絶対」「必ず」「最強」「No.1」も使わない
- 数字は年齢・月齢と、商品名に入っている数字だけ
- ASIN のコードを本文に書かない (asin 欄にだけ書く)
- 「choose」は全部の商品に 1 件ずつ (計 {n} 件)。when は「どんな子・家庭なら」を互いに違う切り口で。why は {wmin} 字以上で、短所 (cons) も理由に使う
- 「axes」は年齢・価格・スコア以外の比べる項目を 2〜4 個 (例: 構成・中身・遊び方・付属品)。values に全商品の値を短く。全商品で同じになる項目は入れない
- 「same_points」はどの型でも変わらない点を 2〜4 件。「upgrade」は高い型・大きい型を選ぶ境目を 1〜2 文
- 「not_for」はこのシリーズを選ばない方がいい場合を 1〜3 件。「faq」は親が実際に迷う質問 2〜4 件
- 「lead」は {lmin}〜{lmax} 字で、「○○を重く見るなら A、△△なら B」の分かれ目を先に書く
- 文体は「です・ます」

出力は次の形の JSON だけ (前後に説明を付けない):
{{"lead": "...", "choose": [{{"asin": "...", "when": "...", "why": "..."}}], "axes": [{{"label": "...", "values": {{"<asin>": "..."}}}}], "same_points": ["..."], "upgrade": "...", "not_for": ["..."], "faq": [{{"q": "...", "a": "..."}}]}}

【事実】
"""


def build_prompt(key: str, records, raw_index, mm_index, *, per_asin_dir: Path) -> str:
    cfg = SERIES_COMPARE[key]
    products = []
    for label, r in select_models(key, records, raw_index, per_asin_dir=per_asin_dir):
        raw = raw_index[r.asin]
        p = raw.get("product") or {}
        specs = raw.get("technical_specs") or {}
        products.append({
            "asin": r.asin,
            "model": label,
            "name": r.name,
            "target_age": p.get("target_age"),
            "features": list(p.get("features") or [])[:6],
            "specs_other": list(specs.get("other") or [])[:6],
            "pros": list(p.get("pros") or [])[:4],
            "cons": list(p.get("cons") or [])[:3],
            "score_100": r.ivs_100,
        })
    head = PROMPT_HEAD.format(label=cfg["label"], n=len(products), wmin=WHY_MIN, lmin=LEAD_MIN, lmax=LEAD_MAX)
    return head + json.dumps({"series": cfg["label"], "products": products}, ensure_ascii=False, indent=1) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cmd", choices=("prompt", "gate"))
    ap.add_argument("key", choices=sorted(SERIES_COMPARE))
    ap.add_argument("--articles", default="data/articles")
    ap.add_argument("--per-asin", default="data/raw/per_asin")
    ap.add_argument("--raw-root", default="data/raw")
    a = ap.parse_args(argv)
    import ip_hubs
    records, raw_index, mm_index = ip_hubs._load_context(Path(a.articles), Path(a.per_asin), Path(a.raw_root))
    if a.cmd == "prompt":
        sys.stdout.write(build_prompt(a.key, records, raw_index, mm_index, per_asin_dir=Path(a.per_asin)))
        return 0
    payload = build_payload(a.key, records, raw_index, mm_index, per_asin_dir=Path(a.per_asin),
                            generated_at="gate")
    if payload.get("skipped"):
        print(f"NG {a.key}: {payload['skipped']}")
        return 1
    print(f"OK {a.key}: {payload['count']} models, {len(payload['compare_page']['columns'])} columns")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
