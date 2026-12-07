#!/usr/bin/env python3
"""judge_title_only_decision.py — title_only の YouTube 候補を Gemini Decision 1 で判定する影運転。

なぜ:
  filter_raw_per_asin.py の「裏付け語なし」経路 (title_chunks) で採用された YouTube 候補には
  ``_match: "title_only"`` が付き、公開経路 (exclude_title_only) では除外される。ターゲット名が
  一般語の ASIN で別商品が混ざるため (#8122: 282 件中 20 件)。人が確認した組だけは
  data/title_only_verified.json に載せて使っている (#8320)。

  判定専用モデル Gemini Decision 1 (Decisions API, 確率と確信度を返す) に「同じ商品の動画か」を
  Yes/No で聞いたところ、上の 282 件 (人の目視ラベル) で
    今の規則 (allows_title_only_path):  same 193/257 を残す・別商品 5/20 が混じる
    Decision の確率 >= 0.95:           same 232/257 を残す・別商品 1/20 が混じる
  だった (2026-12-06 の試験。閾値は同じ 282 件で見たので甘めの見積もり)。

  このスクリプトはその判定を本番の title_only 候補に当てて **記録するだけ**。
  per_asin の JSON も title_only_verified.json も書き換えない。数週間分を数えてから、
  採用 (例: 確率 >= 0.95 を title_only_verified 相当に扱う) を別の PR で決める。

どこで回すか:
  K8 で手動か定時タスクで回す (鍵は K8 の secrets にだけある)。GitHub Actions では回さない
  (public のログに出る・Actions に鍵を置いていない)。出力先は --out で必ず指定する
  (リポジトリの外を想定)。

枠:
  Decision 1 は無料枠で使う (K 2026-12-06)。--max-calls で 1 回の呼び出し数に上限を付け、
  判定済みの (ASIN, URL) は出力ファイルを見て二度と聞かない。

使い方:
  python scripts/judge_title_only_decision.py --out <リポジトリ外>/title_only_decisions.jsonl \
      --key-file <GEMINI_API_KEY を持つ env ファイル> [--max-calls 300] [--include-verified]
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import pathlib
import re
import sys
import time
from datetime import datetime, timezone
from typing import Callable, Iterable, Optional

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import filter_raw_per_asin as frpa  # noqa: E402

logger = logging.getLogger("judge_title_only_decision")

API_URL = "https://generativelanguage.googleapis.com/v1beta/decisions"
MODEL = "gemini-decision-1"
# 試験 (282 件) で別商品の混入が 1/20 まで下がった線。集計の目安に使うだけで、判定には使わない
ADOPT_THRESHOLD = 0.95
REJECT_THRESHOLD = 0.2
MATCH_KINDS = ("title_only", "title_only_verified")

QUESTION = {
    "same_product": {
        "type": "noul",
        "instructions": (
            "Is the YouTube video (`video_title`) about the exact same product as the toy sold on Amazon "
            "(`amazon_title`, short name `target_title`)?"
        ),
        "criteria": {
            "true_description": (
                "The video reviews, unboxes, plays, or explains this same toy product (same item, any language)."
            ),
            "false_description": (
                "The video is about something else that merely shares a word or name: a different product, "
                "a game, food, music, fishing gear, an organization, or an unrelated topic."
            ),
        },
    }
}


class DecisionError(RuntimeError):
    pass


def load_key(key_file: Optional[str]) -> str:
    """環境変数 GEMINI_API_KEY、無ければ --key-file (KEY=VALUE の行を持つ env 形式) から読む。"""
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if key:
        return key
    if key_file:
        try:
            lines = pathlib.Path(key_file).read_text(encoding="utf-8").splitlines()
        except OSError as e:
            raise DecisionError(f"cannot read --key-file: {e.__class__.__name__}")
        for line in lines:
            m = re.match(r"\s*GEMINI_API_KEY\s*=\s*(.+?)\s*$", line)
            if m:
                key = m.group(1).strip().strip('"').strip("'")
                if key:
                    return key
    raise DecisionError("GEMINI_API_KEY is not set (env or --key-file)")


def iter_candidates(raw_dir: pathlib.Path, kinds: Iterable[str]) -> Iterable[dict]:
    """per_asin/<ASIN>/youtube.json から _match が kinds の項目を (asin, url, video_title, match) で返す。"""
    kinds = set(kinds)
    for path in sorted((raw_dir / "per_asin").glob("*/youtube.json")):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        items = doc.get("items") if isinstance(doc, dict) else None
        if not isinstance(items, list):
            continue
        for it in items:
            if not isinstance(it, dict) or it.get("_match") not in kinds:
                continue
            url = it.get("url") or it.get("link")
            if not url:
                continue
            yield {"asin": path.parent.name, "url": url,
                   "video_title": str(it.get("title") or ""), "match": it["_match"]}


def load_done(out_path: pathlib.Path) -> set:
    done = set()
    if not out_path.exists():
        return done
    for line in out_path.read_text(encoding="utf-8").splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if isinstance(r, dict) and r.get("asin") and r.get("url"):
            done.add((r["asin"], r["url"]))
    return done


def build_body(amazon_title: str, target_title: str, video_title: str) -> dict:
    payload = {"amazon_title": amazon_title or target_title,
               "target_title": target_title or amazon_title,
               "video_title": video_title}
    return {"model": MODEL, "input": json.dumps(payload, ensure_ascii=False), "questions": QUESTION}


def ask(body: dict, key: str, post: Callable, sleep: Callable = time.sleep, retries: int = 3) -> dict:
    """1 回の判定。429/5xx と通信エラーは待って再試行 (5s, 10s, 15s = 最大 30s。timeout 60s x 4 回を
    足しても 1 件あたり最悪 4.5 分)。それ以外の失敗は DecisionError で止める。"""
    for attempt in range(retries + 1):
        try:
            r = post(API_URL, json=body, headers={"x-goog-api-key": key}, timeout=60)
        except Exception as e:  # requests の通信エラー (鍵は URL でなくヘッダーなので型名だけ出す)
            if attempt < retries:
                sleep(5 * (attempt + 1))
                continue
            raise DecisionError(f"request failed: {e.__class__.__name__}")
        if r.status_code == 200:
            try:
                j = r.json()
                a = j["answers"]["same_product"]
                return {"p_yes": float(a["noul"]), "conf": float(a["confidence"]),
                        "tokens": int(j.get("usage", {}).get("total_input_tokens", 0))}
            except (ValueError, KeyError, TypeError) as e:
                raise DecisionError(f"unexpected response: {e.__class__.__name__}")
        if r.status_code in (429, 500, 502, 503, 504) and attempt < retries:
            sleep(5 * (attempt + 1))
            continue
        # 本文に鍵が混ざることは無いはずだが、念のため伏せてから切る
        raise DecisionError(f"HTTP {r.status_code}: {str(r.text).replace(key, '<KEY>')[:200]}")
    raise DecisionError("unreachable")


def summarize(rows: list) -> dict:
    out = {"judged": len(rows), "tokens": sum(r.get("tokens", 0) for r in rows)}
    for kind in MATCH_KINDS:
        rs = [r for r in rows if r.get("match") == kind]
        out[kind] = {"n": len(rs),
                     "adopt": sum(r["p_yes"] >= ADOPT_THRESHOLD for r in rs),
                     "reject": sum(r["p_yes"] < REJECT_THRESHOLD for r in rs)}
    return out


def run(root: pathlib.Path, out_path: pathlib.Path, key: str, max_calls: int,
        include_verified: bool, post: Callable, sleep: Callable = time.sleep,
        interval: float = 0.4) -> dict:
    raw_dir = root / "data" / "raw"
    amazon_path = raw_dir / "amazon.json"
    amazon_items = []
    if amazon_path.exists():
        amazon_items = json.loads(amazon_path.read_text(encoding="utf-8")).get("items", [])
    targets = frpa.collect_targets(amazon_items, root / "data" / "articles")

    kinds = MATCH_KINDS if include_verified else ("title_only",)
    done = load_done(out_path)
    todo = []
    for c in iter_candidates(raw_dir, kinds):
        k = (c["asin"], c["url"])
        if k not in done:
            done.add(k)  # 同じ youtube.json 内の URL 重複も 1 回だけ聞く
            todo.append(c)
    max_calls = max(0, max_calls)
    logger.info("candidates to judge: %d (cap: %d)", len(todo), max_calls)

    new_rows = []
    out_path.parent.mkdir(parents=True, exist_ok=True)
    # 前回が行の途中で切れていたら、次の行と繋がらないよう改行を足す
    if out_path.exists() and out_path.stat().st_size > 0:
        with out_path.open("rb") as fb:
            fb.seek(-1, os.SEEK_END)
            needs_newline = fb.read(1) != b"\n"
        if needs_newline:
            with out_path.open("a", encoding="utf-8") as f:
                f.write("\n")
    with out_path.open("a", encoding="utf-8") as f:
        for c in todo[:max_calls]:
            amazon_title = frpa.load_per_asin_amazon_title(raw_dir, c["asin"])
            target_title = targets.get(c["asin"], "")
            res = ask(build_body(amazon_title, target_title, c["video_title"]), key, post, sleep)
            row = {**c, "target_title": target_title, "amazon_title": amazon_title, **res,
                   "model": MODEL, "judged_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            f.flush()
            new_rows.append(row)
            sleep(interval)
    s = summarize(new_rows)
    s["remaining"] = max(0, len(todo) - max_calls)
    return s


def main(argv: Optional[list] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", required=True, help="判定結果を追記する JSONL (リポジトリの外を想定)")
    ap.add_argument("--key-file", help="GEMINI_API_KEY=... の行を持つ env ファイル (環境変数が優先)")
    ap.add_argument("--root", default=".", help="リポジトリのルート")
    ap.add_argument("--max-calls", type=int, default=300, help="1 回の実行で API を呼ぶ上限")
    ap.add_argument("--include-verified", action="store_true",
                    help="人が確認済みの title_only_verified も判定する (一致率を見るため)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        import requests
        key = load_key(args.key_file)
        s = run(pathlib.Path(args.root), pathlib.Path(args.out), key, args.max_calls,
                args.include_verified, requests.post)
    except DecisionError as e:
        logger.error("stopped: %s", e)
        return 1
    print(json.dumps(s, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
