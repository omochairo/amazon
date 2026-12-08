#!/usr/bin/env python3
"""記事の中盤 5 セクションの「単調さ」を数える観測用スクリプト（navi-brain#165 R2）。

合否には使わない（#165 4 章 F「検査で縛らない」）。記事の期間ごとに同じ指標を並べて、
プロンプトの版の前後を比べるために使う。

使い方:
    python scripts/narrative_monotony.py --src data/articles \
        --split 2026-11-15 --split 2026-12-09 [--json out.json]

`--split` で日付（記事の `date`）の区切りを渡すと、その区切りごとの群に分けて並べる。
ファイルは ASIN ごとに最新の 1 本だけ数える（書き直し前の古いファイルを二重に数えない）。
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
from collections import Counter
from pathlib import Path

SECTIONS = ("why_this_product", "daily_use", "safety_note", "gift_appeal", "closing")

# 文の区切り（。！？ と閉じ括弧の後）
_SENT_RE = re.compile(r"[^。！？!?]+[。！？!?]+[」』）)]*|[^。！？!?]+$")

# 書いた時点の価格・在庫（T12）。本文に凍った金額・在庫を書いた文
PRICE_STOCK_RE = re.compile(
    r"[0-9０-９][0-9０-９,，]*\s*円|残り\s*[0-9０-９]+\s*点|在庫(?:あり|なし|切れ|が少な|わずか)|執筆時点"
)

# まとめの最後の文が「薦めて終わる」（T11）。否定・条件分けの語があれば除く
RECOMMEND_RE = re.compile(
    r"おすすめ|オススメ|ぴったり|最適|選択肢|一品|満足|後悔|てみてください|ではないでしょうか|納得|間違いな|自信を持って|候補"
)
NOT_RECOMMEND_RE = re.compile(
    r"向かな|おすすめしませ|おすすめできませ|別の商品|他の商品|ほかの商品|他セット|別のセット|見送|避け|なら別|ならほか|なら他"
)
# まとめの 2 要素目以降で、別の選択肢を薦めている文（「〜を選ぶほうが」「〜のほうが向いています」）
ALT_RE = re.compile(r"選ぶ(?:ほう|方|の)が|(?:ほう|方)が(?:向|合|満足|安心|無難)|が(?:向いて|適して|合い)います|目的に沿")


def split_sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENT_RE.findall(text or "") if s.strip()]


def as_list(value) -> list[str]:
    if isinstance(value, list):
        return [str(v) for v in value if str(v).strip()]
    if isinstance(value, str) and value.strip():
        return [p for p in re.split(r"\n+", value) if p.strip()]
    return []


def _strip_names(text: str, names: list[str]) -> str:
    for n in names:
        if n and len(n) >= 2:
            text = text.replace(n, "")
    return text


def _grams(text: str, n: int = 8) -> set[str]:
    t = re.sub(r"[\s、。「」『』（）()・！？!?,，.]", "", text)
    return {t[i : i + n] for i in range(len(t) - n + 1)} if len(t) >= n else set()


def latest_per_asin(src: Path) -> list[Path]:
    best: dict[str, Path] = {}
    for p in sorted(src.glob("*.json")):
        m = re.match(r"(\d{4}-\d{2}-\d{2})-([A-Z0-9]{10})\.json$", p.name)
        if not m:
            continue
        asin = m.group(2)
        if asin not in best or p.name > best[asin].name:
            best[asin] = p
    return list(best.values())


def article_metrics(doc: dict) -> dict | None:
    nar = doc.get("narrative")
    if not isinstance(nar, dict):
        return None
    product = doc.get("product") or {}
    names = [str(product.get("name") or ""), str(product.get("brand") or ""), str(doc.get("title") or "")]
    secs = {k: as_list(nar.get(k)) for k in SECTIONS}
    if not any(secs.values()):
        return None
    out: dict = {"sections": {}}
    sec_grams: dict[str, list[set[str]]] = {}
    for k, paras in secs.items():
        sents_per_para = [split_sentences(p) for p in paras]
        text = "".join(paras)
        out["sections"][k] = {
            "paras": len(paras),
            "one_sentence_paras": sum(1 for s in sents_per_para if len(s) == 1),
            "chars": len(text),
            "first": paras[0] if paras else "",
            "price_stock": bool(PRICE_STOCK_RE.search(text)),
        }
        sec_grams[k] = [_grams(_strip_names(s, names)) for ss in sents_per_para for s in ss]
    # セクションをまたいだ 8 字の重複（文単位）
    total = dup = 0
    for k, glist in sec_grams.items():
        others: set[str] = set()
        for k2, g2 in sec_grams.items():
            if k2 != k:
                for g in g2:
                    others |= g
        for g in glist:
            total += 1
            if g & others:
                dup += 1
    out["sentences"] = total
    out["dup_sentences"] = dup
    closing = secs.get("closing") or []
    last = split_sentences(closing[-1])[-1] if closing and split_sentences(closing[-1]) else ""
    closing_text = "".join(closing)
    has_alt = bool(NOT_RECOMMEND_RE.search(closing_text)) or any(ALT_RE.search(c) for c in closing[1:])
    out["closing_recommends"] = bool(RECOMMEND_RE.search(last)) and not has_alt
    out["closing_has_not_for"] = has_alt
    return out


def summarize(rows: list[dict]) -> dict:
    n = len(rows)
    if not n:
        return {"articles": 0}
    res: dict = {"articles": n, "sections": {}}
    all_paras = sum(r["sections"][k]["paras"] for r in rows for k in SECTIONS if k in r["sections"])
    one = sum(r["sections"][k]["one_sentence_paras"] for r in rows for k in SECTIONS if k in r["sections"])
    res["one_sentence_para_rate"] = round(one / all_paras, 3) if all_paras else None
    for k in SECTIONS:
        secs = [r["sections"][k] for r in rows if r["sections"].get(k, {}).get("paras")]
        if not secs:
            continue
        firsts = Counter(s["first"][:5] for s in secs)
        top, top_n = firsts.most_common(1)[0]
        res["sections"][k] = {
            "paras_median": statistics.median(s["paras"] for s in secs),
            "chars_median": statistics.median(s["chars"] for s in secs),
            "question_opener_rate": round(sum(1 for s in secs if s["first"].startswith("「")) / len(secs), 3),
            "top_opener": top,
            "top_opener_rate": round(top_n / len(secs), 3),
            "price_stock_rate": round(sum(1 for s in secs if s["price_stock"]) / len(secs), 3),
        }
    chars = [
        statistics.pstdev([r["sections"][k]["chars"] for k in SECTIONS if r["sections"].get(k, {}).get("paras")])
        for r in rows
        if sum(1 for k in SECTIONS if r["sections"].get(k, {}).get("paras")) >= 2
    ]
    res["section_chars_stdev_median"] = round(statistics.median(chars), 1) if chars else None
    sents = sum(r["sentences"] for r in rows)
    res["dup_sentence_rate"] = round(sum(r["dup_sentences"] for r in rows) / sents, 3) if sents else None
    res["closing_recommends_rate"] = round(sum(1 for r in rows if r["closing_recommends"]) / n, 3)
    res["closing_has_not_for_rate"] = round(sum(1 for r in rows if r["closing_has_not_for"]) / n, 3)
    res["narrative_price_stock_rate"] = round(
        sum(1 for r in rows if any(r["sections"][k]["price_stock"] for k in r["sections"])) / n, 3
    )
    return res


def run(src: Path, splits: list[str]) -> dict:
    bounds = sorted(splits)
    groups: dict[str, list[dict]] = {}
    for p in latest_per_asin(src):
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        m = article_metrics(doc)
        if m is None:
            continue
        date = str(doc.get("date") or p.name[:10])[:10]
        label = f"<{bounds[0]}" if bounds else "all"
        for i, b in enumerate(bounds):
            if date >= b:
                label = f">={b}" if i == len(bounds) - 1 else f"{b}..{bounds[i + 1]}"
        groups.setdefault(label, []).append(m)
    return {k: summarize(v) for k, v in sorted(groups.items())}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--src", default="data/articles")
    ap.add_argument("--split", action="append", default=[], help="記事の date の区切り (YYYY-MM-DD)")
    ap.add_argument("--json", help="結果を JSON で書き出す")
    args = ap.parse_args(argv)
    result = run(Path(args.src), args.split)
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.json:
        Path(args.json).write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
