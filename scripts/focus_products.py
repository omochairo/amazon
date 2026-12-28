#!/usr/bin/env python3
"""focus_products.py — 注力先のページに並ぶ商品の一覧を出す（navi-brain#185 U6）。

#165・#166 で決めた注力先（キャラクター・新発売・特集ページ）に並ぶ商品を、K8 の Muse の積み込み
（amazon-home-ops の ``muse_enqueue.py`` の起点 ``focus``）に渡す。そこで購入者の口コミを頼み、
声は今までどおり商品ページの「購入者の声」になる。

並ぶ商品は配信ビルドと同じ ``build_category_hubs.py`` で組み立てる（一時フォルダに書くので
作業ツリーは汚さない）。``--features-dir`` を渡すと組み立てずにそのフォルダを読む。

ページの種類（並べる順）:

- ``xmas``      クリスマス × 年齢・性別のページ。期限は 12/24。11/1〜``XMAS_LAST_DAY``（12/20）だけ出す
- ``character`` キャラクター別のまとめ（``ip-*``）と型違いの比較（``cmp-*``）
- ``new``       ランキングに 30 日以内に初めて入った品（トップと年齢別のまとめの新着）
- ``gift``      誕生日 × 年齢のページ・家族で遊べるゲーム

出すのは各ページの ``items``（ページの上に並ぶ商品）だけ。ハブの一覧（lineup）は数が多く、
読者の目に入る商品ではないので入れない。

Usage:
    python scripts/focus_products.py --out focus.json
    python scripts/focus_products.py --features-dir hugo/data/features
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ranking_dates import today_jst  # noqa: E402

KIND_ORDER = ("xmas", "character", "new", "gift")
KIND_LABEL = {"xmas": "クリスマスのページ", "character": "キャラクター別のまとめ",
              "new": "新着（ランキングに初めて入った品）", "gift": "誕生日・家族のゲームのページ"}
XMAS_DUE = (12, 24)
XMAS_LAST_DAY = (12, 20)   # これより後に頼んでも、声が載る前にクリスマスが終わる


def _load(d: Path, name: str) -> Any:
    p = d / f"{name}.json"
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def _pages(d: Path, today: dt.date) -> list[dict[str, Any]]:
    """[{key, kind, label, url, due, items}] を返す。"""
    out: list[dict[str, Any]] = []
    # クリスマスのページは 11 月から 12/20 まで（それより前は探される時期ではなく、後は声が間に合わない）
    xmas_open = today.month == 11 or (today.month == 12 and today.day <= XMAS_LAST_DAY[1])
    if xmas_open:
        due = dt.date(today.year, *XMAS_DUE).isoformat()
        for e in _load(d, "xmas_index") or []:
            payload = _load(d, e.get("key", "")) or {}
            out.append({"key": e["key"], "kind": "xmas", "label": f"クリスマス {e.get('label', '')}".strip(),
                        "url": e.get("url", ""), "due": due, "items": payload.get("items") or []})
    hubs = {h.get("key"): h for h in _load(d, "hub_index") or []}
    for p in sorted(d.glob("ip-*.json")) + sorted(d.glob("cmp-*.json")):
        key = p.stem
        payload = json.loads(p.read_text(encoding="utf-8"))
        url = (hubs.get(key) or {}).get("url") or (payload.get("compare_page") or {}).get("url") or ""
        label = payload.get("label") or key
        out.append({"key": key, "kind": "character",
                    "label": f"{label}{'の比較' if key.startswith('cmp-') else 'のおもちゃ'}",
                    "url": url, "due": "", "items": payload.get("items") or []})
    na = _load(d, "new_arrivals") or {}
    if na.get("top"):
        out.append({"key": "new-top", "kind": "new", "label": "トップの新着", "url": "/",
                    "due": "", "items": na["top"]})
    for hub, items in sorted((na.get("age") or {}).items()):
        out.append({"key": f"new-{hub}", "kind": "new", "label": f"{(hubs.get(hub) or {}).get('label', hub)}の新着",
                    "url": (hubs.get(hub) or {}).get("url", ""), "due": "", "items": items or []})
    for e in _load(d, "birthday_index") or []:
        payload = _load(d, e.get("key", "")) or {}
        out.append({"key": e["key"], "kind": "gift", "label": f"誕生日 {e.get('label', '')}".strip(),
                    "url": e.get("url", ""), "due": "", "items": payload.get("items") or []})
    fg = _load(d, "family-games")
    if fg:
        out.append({"key": "family-games", "kind": "gift", "label": fg.get("label") or "家族で遊べるゲーム",
                    "url": "/family-games/", "due": "", "items": fg.get("items") or []})
    ind = _load(d, "indoor-play")
    if ind:
        out.append({"key": "indoor-play", "kind": "gift", "label": ind.get("label") or "体を動かす室内遊具",
                    "url": "/indoor-play/", "due": "", "items": ind.get("items") or []})
    mag = _load(d, "magnet-blocks")
    if mag:
        out.append({"key": "magnet-blocks", "kind": "gift", "label": mag.get("label") or "マグネットブロック",
                    "url": "/magnet-blocks/", "due": "", "items": mag.get("items") or []})
    return out


def collect(d: Path, today: dt.date) -> list[dict[str, Any]]:
    """商品ごとにまとめ、注力の強い順に並べる。

    順: 期限の近いもの（クリスマス）→ ページの種類（KIND_ORDER）→ ページの中の順位 → 並ぶページの多いもの。
    """
    by_asin: dict[str, dict[str, Any]] = {}
    for page in _pages(d, today):
        for i, it in enumerate(page["items"]):
            asin = str(it.get("asin") or "").upper()
            if not asin.startswith("B0") or len(asin) != 10:
                continue
            rank = it.get("rank") if isinstance(it.get("rank"), int) else i + 1
            rec = by_asin.setdefault(asin, {"asin": asin, "name": it.get("name") or "", "pages": []})
            rec["pages"].append({"key": page["key"], "kind": page["kind"], "label": page["label"],
                                 "url": page["url"], "rank": rank, "due": page["due"]})
    out = []
    for rec in by_asin.values():
        pages = sorted(rec["pages"], key=lambda p: (KIND_ORDER.index(p["kind"]), p["rank"]))
        rec["pages"] = pages
        rec["kind"] = pages[0]["kind"]
        rec["due"] = min((p["due"] for p in pages if p["due"]), default="")
        rec["best_rank"] = pages[0]["rank"]
        out.append(rec)
    out.sort(key=lambda r: (r["due"] or "9999", KIND_ORDER.index(r["kind"]), r["best_rank"], -len(r["pages"]), r["asin"]))
    return out


def build_features(tmp: Path) -> Path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import build_category_hubs  # noqa: PLC0415 — 組み立てるときだけ読む（重い）
    with contextlib.redirect_stdout(sys.stderr):   # 組み立ての件数の出力を JSON に混ぜない
        rc = build_category_hubs.main(["--out-hugo", str(tmp)])
    if rc:
        raise SystemExit(f"build_category_hubs が {rc} で終わった")
    return tmp


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--features-dir", type=Path, help="組み立て済みの hugo/data/features（無ければ組み立てる）")
    ap.add_argument("--out", type=Path, help="書き出す先（無ければ標準出力）")
    ap.add_argument("--today", help="YYYY-MM-DD（試験用）")
    a = ap.parse_args(argv)
    today = dt.date.fromisoformat(a.today) if a.today else today_jst()
    with tempfile.TemporaryDirectory() as t:
        d = a.features_dir or build_features(Path(t))
        products = collect(d, today)
    payload = {"generated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
               "today": today.isoformat(), "kinds": KIND_LABEL, "products": products}
    text = json.dumps(payload, ensure_ascii=False, indent=1) + "\n"
    if a.out:
        a.out.write_text(text, encoding="utf-8")
        print(f"focus_products: {len(products)} 商品 → {a.out}", file=sys.stderr)
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
