#!/usr/bin/env python3
"""Select articles to rewrite, ordered by prompt generation + slug date asc.

Used by .github/workflows/12-rewrite-idle-fill.yml to fill idle Jules slots
with rewrites of low-quality / old-prompt articles when new-ASIN fetch supply
is low (Issue #812).

Priority key (lower = higher priority):
-1. **今の sources_v5 で不合格**で、下の tier 0〜2 と同じ意味で書き直しの見込みがある記事
   (#4828。自己引用・sources 欄なし・施行日後の参照不足)。navi.omcha.jp 自身の出典は
   サイト数に数えない (gate と同じ)。
0. 出典の裏付けが足りず、**書き直せば足りる見込みがある**記事 (navi-brain#92 手順 5)。
   sources_v5 を「本文から参照された非販売の出典が別々のサイトで 2 件以上」に変えたとき、
   既存記事は施行日前の救済で落とさなかった。そのうち次の順で書き直す
   (積む量は 12-rewrite-idle-fill の待ち行列の上限で絞られる):

   - tier 0: 参照された非販売が 0 サイトで、書き直しの材料がある
   - tier 1: 参照された非販売が 1 サイトで、書き直しの材料がある
   - tier 2: 参照された非販売が 0 サイトで、第三者の候補をまだ一度も集めていない
     (選ばれると 34-third-party-sources が先頭で集める。1 回の検索で済む)

   「材料がある」= 前の記事が非販売を 2 サイト以上持っている (参照を付けていなかった
   だけ。build_jules_prompt が候補として渡す)、または記事を書いた後に集めた第三者の
   候補で非販売 2 サイトに届く。**どちらでもない記事は優先しない**: 前回と同じ材料で
   書き直しても同じ結果になり、Jules の枠を使って gate で落ちるだけになる。
1. pre-v7 (slug date < ``quality_gate.HOW_TO_CHOOSE_ENFORCE_FROM``) before post-v7.
   「古いプロンプトで書かれた記事ほどリライトの価値が高い」という #812 の意図を、
   実在するシグナル (施行日) で表す。
2. slug date ascending (older first) within each generation.

2026-08-09 に ``total_score`` 昇順をやめた理由 (実データ 1,903 記事の実測):

  - quality_gate の total_score は min=92 / p50=97 / max=99 で、20 check 中 19 が
    コーパス全体で一度も失敗していない。既定の ``--min-score 60`` は分布の最小値より
    32 点低く、閾値として何も選別していない。順序付けの材料にできる分散が無い。
  - ``<slug>.quality.json`` sidecar は 2026-05-28 を最後に 1 件も生成されていない
    (1,903 記事中 233 件のみ保持。04-validate は mktemp した一時ディレクトリに書いて
    捨てており、commit される経路が無い)。
  - 結果として「sidecar 欠落 → -1 で最優先」の規則が実際に並べていたのは品質ではなく
    **sidecar 生成が止まった日**だった。sidecar を持つ 233 件 (2026-05-14〜05-28 =
    サイト最古の pre-v7 記事) が、より新しい 1,669 件 (post-v7 を含む) の**後ろ**に
    回されていた。実測ペース 12 件/日 では約 140 日後にしか着手されない。

``total_score`` / ``passed`` は観察用に引き続き読み、stderr のログに出す。

Excludes ASINs that are already being processed: jules-lock branches + open PR
titles. The exclude-file is produced by the workflow with a `gh api` call and
passed in here as a flat text file.
"""
from __future__ import annotations

import argparse
import collections
import datetime as _dt
import glob
import json
import os
import pathlib
import re
import sys
from typing import Iterable

# v7 施行日は quality_gate を単一情報源とする (audit_uniqueness.cohort_for_slug と
# 同じ定数を見ることで pre/post v7 の線引きが 2 箇所でずれないようにする)。
from quality_gate import (
    HOW_TO_CHOOSE_ENFORCE_FROM,
    _is_legacy_article,
    _non_sales_sites,
    _referenced_non_sales_sites,
    check_sources_v5,
)
import self_domain
import score_per_asin_info as sc
# #5490: 生成されようがない ASIN を選ばないための適格性判定。
# 判定は rewrite_queue が SSOT (詳細は rewrite_queue.sources_exhausted の docstring)。
import rewrite_queue
from rewrite_queue import load_markers, sources_exhausted

_ASIN_RE = re.compile(r"(B0[A-Z0-9]{8})")
_SLUG_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})-(B0[A-Z0-9]{8})$")
_SIDECAR_SUFFIXES = (".quality.json", ".enrichment.json", ".seo.json")


# 書き直しの優先度 (navi-brain#92)。数字が小さいほど先。出典で優先しない記事は _TIER_REST
_TIER_REST = 3
# #4828: **今の sources_v5 で不合格**で、書き直せば通る見込みがある記事。tier 0〜2 は
# 施行日前の救済で合格している記事も含むので、それより先に置く。週次 census
# (48-quality-census) で不合格のまま何週も残っていた記事 (自己引用・sources 欄なし・
# 施行日後の 1 サイト) が、選定では tier 3 の後ろの方にいて書き直しが回ってこなかった。
_TIER_GATE_FAIL = -1

# #165 T16: 検索に出ているページは自動の書き直しから外す。直近 PROTECT_WINDOW_DAYS 日の
# 表示回数の合計が PROTECT_MIN_IMPRESSIONS 以上の商品ページ (しきい値はここ 1 か所)。
# 書き直しは題・見出し・本文を丸ごと作り直すので、表示のあるページほど失うものが大きい。
# 2026-12-30 までの 200 は、同じ日を 2 回数えた合計に対する値だった (navi-brain#301)。守る範囲は変えずに半分にした。
PROTECT_MIN_IMPRESSIONS = 100
PROTECT_WINDOW_DAYS = 28
GSC_BY_PAGE = "data/analytics/history/gsc_by_page.jsonl"
_PRODUCT_PAGE_RE = re.compile(r"/products/(b0[a-z0-9]{8})/?(?:[?#]|$)", re.IGNORECASE)


def page_impressions(path: str = GSC_BY_PAGE, days: int = PROTECT_WINDOW_DAYS) -> dict[str, int]:
    """gsc_by_page.jsonl の直近 ``days`` 日を ASIN ごとに表示回数で合計する。

    窓の右端は今日ではなくデータ側の最新日 (GSC は数日遅れて届き、日が欠けることもある。
    fetch_third_party_sources._gsc_page_impressions と同じ数え方)。ファイルが無い・空・
    壊れた行は数えない (空の dict を返し、選定を止めない)。
    """
    rows: list[tuple[str, str, int]] = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    r = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(r, dict) or not isinstance(r.get("date"), str):
                    continue
                try:
                    parsed_date = _dt.date.fromisoformat(r["date"][:10])
                except ValueError:
                    continue
                date_text = parsed_date.isoformat()
                m = _PRODUCT_PAGE_RE.search(str(r.get("page") or ""))
                if not m:
                    continue
                try:
                    imp = int(r.get("impressions") or 0)
                except (TypeError, ValueError):
                    continue
                rows.append((date_text, m.group(1).upper(), imp))
    except OSError:
        return {}
    if not rows:
        return {}
    end = max(d for d, _, _ in rows)
    try:
        start = (_dt.date.fromisoformat(end) - _dt.timedelta(days=max(1, days) - 1)).isoformat()
    except ValueError:
        return {}
    out: dict[str, int] = {}
    for d, asin, imp in rows:
        if start <= d <= end:
            out[asin] = out.get(asin, 0) + imp
    return out


def split_protected(
    candidates: Iterable[dict],
    impressions: dict[str, int],
    threshold: int = PROTECT_MIN_IMPRESSIONS,
) -> tuple[list[dict], list[str]]:
    """``(残す候補, 外した ASIN)`` を返す。外すのは表示回数が ``threshold`` 以上の ASIN。

    並び順は変えない。外した ASIN は ``select`` の deferred と同じく捨てずに返し、
    呼び出し側がログに出す。
    """
    kept: list[dict] = []
    protected: list[str] = []
    for c in candidates:
        if impressions.get(c["asin"], 0) >= threshold:
            protected.append(c["asin"])
        else:
            kept.append(c)
    return kept, protected


def _source_outlook(path: str, asin: str, date: str,
                    per_asin: pathlib.Path = sc.PER_ASIN_DIR) -> tuple:
    """(本文から参照された非販売のサイト数, 書き直しの優先 tier)。判定しない記事は (None, _TIER_REST)。

    v5 より前の記事 (legacy) と sources 欄の無い記事は sources_v5 の対象外なので None。
    tier の決め方はモジュール docstring の Priority key 0。
    """
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None, _TIER_REST
    if not isinstance(data, dict) or _is_legacy_article(data):
        return None, _TIER_REST
    # #4828: sources 欄の無い (null を含む) v5 記事は gate で不合格 (#8934)。
    # gate と同じく出典 0 件として扱う。ref_sites は navi.omcha.jp 自身を除いた数
    srcs = data.get("sources") or []
    if not isinstance(srcs, list):
        return None, _TIER_REST
    with_url = [s for s in srcs if isinstance(s, dict) and s.get("url")]
    # #4828: navi.omcha.jp 自身は gate では出典にならない (#9199) ので数えない。
    # 数えていたため、自己引用を含めて 2 サイトの記事が「足りている」扱いになっていた
    valid = [s for s in with_url if not self_domain.is_navi_self(str(s["url"]))]
    self_cited = len(valid) < len(with_url)
    ref = len(_referenced_non_sales_sites(valid, data))
    if ref >= 2 and not self_cited:
        return ref, _TIER_REST
    gate_fail = not check_sources_v5(data).passed
    # 前の記事が非販売を 2 サイト以上持っている = 参照を付ければ足りる
    in_hand = len(_non_sales_sites(valid)) >= 2
    tp = sc._load(pathlib.Path(per_asin) / asin / "third_party_sources.json")
    fetched = str(tp.get("fetched_at") or "")[:10] if isinstance(tp, dict) else ""
    # 記事を書いた後に集めた候補で 2 サイトに届く = 前回の生成には無かった材料。
    # 前の記事の出典 (prior_article_sites) は前回もあった材料なので数えない。候補が
    # 空振りなら、news・omcha.jp だけで 2 に届いても「増えた」とは言えない
    new_material = False
    if fetched and fetched > date:
        r = sc.score_asin(asin, pathlib.Path(per_asin))
        new_material = (r.get("third_party_sites", 0) >= 1
                        and sc.non_sales_material({**r, "prior_article_sites": 0}) >= 2)
    if in_hand or new_material:
        if gate_fail:
            return ref, _TIER_GATE_FAIL
        return ref, ref  # 0 サイト → tier 0 / 1 サイト → tier 1
    if ref == 0 and tp is None:
        return ref, _TIER_GATE_FAIL if gate_fail else 2
    # 材料の無い記事は不合格でも優先しない (前回と同じ材料で書き直しても同じ結果になる)
    return ref, _TIER_REST


def collect_candidates(articles_dir: str) -> list[dict]:
    """Return primary article records as {slug, asin, date, ref_sites, tier}.

    Skips sidecar JSONs and any file whose slug doesn't match YYYY-MM-DD-ASIN.
    """
    out: list[dict] = []
    seen_asin: set[str] = set()
    for path in sorted(glob.glob(os.path.join(articles_dir, "*.json"))):
        base = os.path.basename(path)
        if base.endswith(_SIDECAR_SUFFIXES):
            continue
        slug = base[:-5]
        m = _SLUG_RE.match(slug)
        if not m:
            continue
        date, asin = m.group(1), m.group(2)
        # If two article files reference the same ASIN (shouldn't happen but
        # be defensive: a stale rewrite + fresh one could overlap), keep the
        # older one — the rewrite is meant to replace it.
        if asin in seen_asin:
            continue
        seen_asin.add(asin)
        ref_sites, tier = _source_outlook(path, asin, date)
        # #4826 項目4: 旧 <slug>.quality.json sidecar の読み取りを外した。
        # sidecar の生成は quality_gate 側で廃止済み (main 全量の品質は
        # 48-quality-census.yml が集計 JSON 1 本で観測する) で、リポジトリに
        # 実体も 1 件も残っていない。読んでも必ず (None, None) が返るだけの
        # 経路だったので、選定ロジックからも消す。リライト優先度が sidecar に
        # 依存しないことは #4822 で既に確認済み。
        out.append({
            "slug": slug,
            "asin": asin,
            "date": date,
            "ref_sites": ref_sites,
            "tier": tier,
        })
    return out


def _read_exclude(path: str) -> set[str]:
    if not path or not os.path.exists(path):
        return set()
    out: set[str] = set()
    with open(path, encoding="utf-8") as f:
        for line in f:
            for m in _ASIN_RE.finditer(line):
                out.add(m.group(1))
    return out


def select(
    candidates: Iterable[dict],
    excluded: set[str],
    limit: int,
    generatable=None,
) -> tuple[list[dict], list[str]]:
    """Sort by (出典の tier, pre-v7 first, date asc) and return ``(picked, deferred)``.

    ``total_score`` は順序付けに使わない (理由はモジュール docstring)。日付が読めない
    候補は安全側で post-v7 扱いにする (quality_gate._how_to_choose_enforced と同じ方針)。

    #5490: **生成されようがない ASIN は選ばない。** それを選ぶとマーカーだけが
    永久に残り、次の選定でも同じ ASIN が先頭に来る (実測で最古 56 日・中央値
    30 日の滞留)。判定は rewrite_queue.sources_exhausted が SSOT。

    #9199: 非販売ソースの収集前で「待てば揃う」ASIN は選ぶ。選ばれると
    34-third-party-sources が書き直し待ちとして先頭で集め、揃ってから生成される。
    以前は生成側が今 defer するものを全部外していたため、収集の対象にも入らなかった。

    除外した ASIN は捨てずに第 2 戻り値で返す。**黙って落とすと「選ばれないから
    気付かない」状態になる**ので、呼び出し側がログに出せるようにしておく
    (#4789 の「鳴っていない = 健全とは読めない」と同じ)。
    """
    def key(c: dict) -> tuple[int, int, str]:
        date = c.get("date") or ""
        tier = c.get("tier", _TIER_REST)
        generation = 0 if date and date < HOW_TO_CHOOSE_ENFORCE_FROM else 1
        return (tier, generation, date)

    available = [c for c in candidates if c["asin"] not in excluded]
    available.sort(key=key)

    # 既定は実データの判定。テストは per_asin ディレクトリを作らずに
    # 順序だけを確かめたいので差し替えられるようにしておく。
    check = generatable if generatable is not None else (
        lambda a: not sources_exhausted(a))

    picked: list[dict] = []
    deferred: list[str] = []
    for c in available:
        if len(picked) >= max(limit, 0):
            break
        if check(c["asin"]):
            picked.append(c)
        else:
            deferred.append(c["asin"])
    return picked, deferred


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--articles-dir", default="data/articles")
    ap.add_argument("--limit", type=int, default=8)
    ap.add_argument(
        "--exclude-file",
        default="",
        help=(
            "Path to a text file with excluded ASINs (one per line, or any text "
            "containing B0[A-Z0-9]{8}). Caller populates this from open PR titles "
            "+ jules-lock/<ASIN> branches."
        ),
    )
    ap.add_argument(
        "--out",
        default="",
        help="Write CSV (one ASIN per line) to this path. Default: stdout.",
    )
    ap.add_argument(
        "--queue-dir",
        default=rewrite_queue.QUEUE_DIR,
        help="#5490: 既に依頼済み (マーカーあり) の ASIN を選び直さないために読む。",
    )
    ap.add_argument(
        "--gsc-by-page",
        default=GSC_BY_PAGE,
        help="#165 T16: 検索の表示が多いページを外すために読む (無い・空なら外さない)。",
    )
    args = ap.parse_args()

    # 生成前の判定 (score_asin) が前の記事を読むときも同じディレクトリを見る
    sc.ARTICLES_DIR = pathlib.Path(args.articles_dir)
    candidates = collect_candidates(args.articles_dir)
    excluded = _read_exclude(args.exclude_file)
    # #5490 対処D: 既にマーカーがある ASIN は「依頼済みで生成待ち」なので選び直さない。
    #
    # 呼び出し側が渡す exclude は open PR タイトル + lock ブランチだけで、idle-fill の
    # PR がマージされた瞬間に外れる。一方マーカーは生成が着地するまで残るので、
    # 従来は **同じ ASIN を半日ごとに prepend し直す** 形になっていた。実際 #5358 と
    # #5428 は対象 12 件が完全一致し、後者は日次 fetch の書き換えとコンフリクトして
    # 止まっていた。
    pending = set(load_markers(args.queue_dir))
    if pending:
        excluded = excluded | pending
    # #165 T16: 検索に出ているページは自動の書き直しから外す
    impressions = page_impressions(args.gsc_by_page)
    candidates_for_select, protected = split_protected(candidates, impressions)
    picked, deferred = select(candidates_for_select, excluded, args.limit)

    body = "\n".join(c["asin"] for c in picked)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(body + ("\n" if body else ""))
    else:
        if body:
            print(body)

    print(
        f"[select_rewrite_targets] candidates={len(candidates)} "
        f"excluded={len(excluded)} pending_markers={len(pending)} "
        f"deferred={len(deferred)} protected={len(protected)} "
        f"picked={len(picked)} limit={args.limit}",
        file=sys.stderr,
    )
    tiers = collections.Counter(c.get("tier", _TIER_REST) for c in candidates)
    print(f"  出典で優先する記事 (navi-brain#92・#4828): gate_fail={tiers[_TIER_GATE_FAIL]} "
          f"tier0={tiers[0]} tier1={tiers[1]} "
          f"tier2={tiers[2]}", file=sys.stderr)
    for c in picked:
        print(f"  -> {c['asin']} slug={c['slug']} ref_sites={c.get('ref_sites')} "
              f"tier={c.get('tier')}", file=sys.stderr)
    if protected:
        # ASIN は出さない (表示回数の多い記事が public のログに並ぶ)
        print(
            f"  protected (直近 {PROTECT_WINDOW_DAYS} 日の検索の表示が {PROTECT_MIN_IMPRESSIONS} 回以上"
            f"なので自動の書き直しから外す, #165 T16): {len(protected)} 件",
            file=sys.stderr,
        )
    if deferred:
        # #5490: 黙って落とさない。ここに出続ける ASIN は「素材が無くてリライト
        # できない記事」であり、放置すると古いまま配信され続ける (対処は #5490 案B の
        # 収集レーン)。件数が増え続けるなら、それ自体が別の問題の信号になる。
        print(
            f"  deferred (第三者ソースを収集しても非販売 2 サイトに届かないので選ばない): "
            f"{', '.join(deferred)}",
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
