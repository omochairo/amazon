#!/usr/bin/env python3
"""Rewrite-request queue: decouple "covered" from "needs rewrite" (Issue #2711).

The original idle-fill (#812) requested a rewrite by *deleting* the article body
so 03-invoke-jules pick-asin (which excludes ASINs that already have a body)
would re-pick it. That coupling made deletion the only way to request a rewrite,
so any silently-failed regeneration (Jules quota, amazon.json daily overwrite,
zero-defer #1600, shuffle starvation) left the page permanently 404 -- ~338
bodies were lost this way.

This module is the single source of truth for the decoupled design:

* A rewrite request is a marker file ``data/rewrite_queue/<ASIN>.json`` holding
  ``{asin, old_slug, requested_at}``. The body is NOT touched when the marker is
  written, so a failed regeneration never orphans the page.
* ``eligible_rewrite_asins`` tells pick-asin which *body-present* ASINs are still
  awaiting a fresh body (marker present AND no body newer than ``old_slug``).
  Once a newer-dated body lands the ASIN drops out automatically, so a lingering
  marker can never cause an infinite re-pick loop (self-healing invariant).
* ``cleanup_completed`` removes the stale old body + marker, but ONLY for markers
  whose rewrite already produced a newer body. The old body is therefore deleted
  strictly *after* the replacement exists -- "replace, don't pre-delete".

build_post.py separately renders only the newest body per ASIN, so the transient
"old + new" window never produces a duplicate ``/products/<asin>/`` URL and a
not-yet-regenerated ASIN keeps rendering its old body (no 404).
"""
from __future__ import annotations

import glob
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone

QUEUE_DIR = "data/rewrite_queue"
_ASIN_RE = re.compile(r"^B0[A-Z0-9]{8}$")
_SLUG_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})-(B0[A-Z0-9]{8})$")
_SIDECAR_SUFFIXES = (".quality.json", ".enrichment.json", ".seo.json")

# amazon-navi-brain#39 Step 0-a: 「そのASINが過去にリライトされたか」の来歴台帳。
# append-only (asin_origin.jsonl と同じ思想)。読み取り側が asin ごとに
# completed_at 最大の行を採用する。cleanup_completed が本体を消す度に1行足す他、
# scripts/backfill_rewrite_ledger.py が git 履歴から過去分を1回だけ埋める。
LEDGER_PATH = "data/analytics/rewrite_ledger.jsonl"


def marker_path(asin: str, queue_dir: str = QUEUE_DIR) -> str:
    return os.path.join(queue_dir, f"{asin}.json")


def write_marker(
    asin: str,
    old_slug: str,
    queue_dir: str = QUEUE_DIR,
    requested_at: str | None = None,
) -> str:
    """Write a rewrite-request marker for ``asin``. Returns the marker path.

    Idempotent: re-writing keeps the original ``requested_at`` if a marker
    already exists (so retries don't reset the age of the request).
    """
    if not _ASIN_RE.match(asin):
        raise ValueError(f"Invalid ASIN: {asin!r}")
    os.makedirs(queue_dir, exist_ok=True)
    path = marker_path(asin, queue_dir)
    existing = _load_json(path)
    if requested_at is None:
        requested_at = (
            existing.get("requested_at")
            if isinstance(existing, dict) and existing.get("requested_at")
            else datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        )
    with open(path, "w", encoding="utf-8") as f:
        json.dump(
            {"asin": asin, "old_slug": old_slug, "requested_at": requested_at},
            f,
            ensure_ascii=False,
            indent=2,
        )
    return path


def append_ledger(records: list[dict], path: str = LEDGER_PATH) -> int:
    """Append rewrite-completion records to the ledger (append-only, no dedupe).

    Each record: ``{asin, old_slug, new_slug, completed_at, source}``. The
    ledger is never rewritten in place; readers take the max-``completed_at``
    row per asin (see ``scripts.audit_uniqueness.load_rewrite_ledger``).
    """
    if not records:
        return 0
    out_dir = os.path.dirname(path)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        for rec in records:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return len(records)


def load_markers(queue_dir: str = QUEUE_DIR) -> dict[str, dict]:
    """Return ``{asin: marker_dict}`` for every valid marker in the queue."""
    out: dict[str, dict] = {}
    for path in glob.glob(os.path.join(queue_dir, "*.json")):
        asin = os.path.basename(path)[:-5]
        if not _ASIN_RE.match(asin):
            continue
        d = _load_json(path)
        if isinstance(d, dict):
            out[asin] = d
    return out


def _body_dates_for_asin(asin: str, articles_dir: str) -> list[str]:
    """Return sorted YYYY-MM-DD dates of primary (non-sidecar) bodies for asin."""
    dates: list[str] = []
    for path in glob.glob(os.path.join(articles_dir, f"*-{asin}.json")):
        base = os.path.basename(path)
        if base.endswith(_SIDECAR_SUFFIXES):
            continue
        m = _SLUG_RE.match(base[:-5])
        if m and m.group(2) == asin:
            dates.append(m.group(1))
    return sorted(dates)


def newest_body_slug(asin: str, articles_dir: str = "data/articles") -> str | None:
    """Return the slug of the newest-dated primary body for asin, or None."""
    dates = _body_dates_for_asin(asin, articles_dir)
    return f"{dates[-1]}-{asin}" if dates else None


def _old_date(old_slug: str) -> str:
    m = _SLUG_RE.match(old_slug)
    return m.group(1) if m else ""


def has_newer_body(asin: str, old_slug: str, articles_dir: str) -> bool:
    """True if a body dated strictly after ``old_slug``'s date exists for asin."""
    old = _old_date(old_slug)
    return any(d > old for d in _body_dates_for_asin(asin, articles_dir))


def eligible_rewrite_asins(
    articles_dir: str = "data/articles", queue_dir: str = QUEUE_DIR
) -> set[str]:
    """ASINs that pick-asin should keep eligible despite an existing body.

    = markers whose replacement body has NOT yet landed (still pending). Once a
    newer-dated body exists the ASIN is dropped, so a stale marker cannot cause
    repeated re-picks.
    """
    out: set[str] = set()
    for asin, marker in load_markers(queue_dir).items():
        old_slug = marker.get("old_slug", "") if isinstance(marker, dict) else ""
        if not has_newer_body(asin, old_slug, articles_dir):
            out.add(asin)
    return out


def backlog_asins(
    articles_dir: str = "data/articles",
    queue_dir: str = QUEUE_DIR,
    closed_prs_path: str | None = None,
    now=None,
    pick_exclusion_paths: dict | None = None,
    status_path: str | None = None,
) -> set[str]:
    """12-rewrite-idle-fill の待ち行列上限 (#5490) で数えるマーカー。

    = ``eligible_rewrite_asins`` から、生成側の pick が #9239 で外している ASIN
    (マージされずに close された直後の冷却中・繰り返し close で人の判断待ち) を除いたもの。

    **なぜ除くか**: 上限は「生成側が 1〜2 日で消化できる量まで積む」ためにある。
    冷却中のマーカーは生成側が pick しないので消化されないのに、上限の枠だけを
    埋める。実測 (2026-11-07): マーカー 12 件 = 上限ちょうどのうち 9 件が冷却中・
    人の判断待ちで、残り 3 件は素材待ち。12 は「上限に到達」で積まず、03 は
    リライト候補 0 件の run が 4 回続いた (リライトのレーンが止まった)。

    素材待ち (``is_generatable`` が False) はここでは除かない。34 が集めれば消化
    される見込みがあり、除くと素材待ちのマーカーが際限なく積まれる。

    closed_prs_path は 03 と同じ ``gh pr list --state closed --search is:unmerged
    --json title,closedAt`` の JSON (既定は環境変数 CLOSED_ARTICLE_PRS)。無い・
    読めないときは除かない (従来どおり全マーカーを数える。上限は緩まない側に倒す)。

    #11311: 冷却中と同じ理由で、pick が全プール共通で外す ASIN (FAILED 続き・
    blocklist・退避中・ジャンル不一致) も除く (``pick_excluded_asins``)。
    pick_exclusion_paths はその読み先の差し替え (テスト用)。
    """
    pending = eligible_rewrite_asins(articles_dir, queue_dir)
    if not pending:
        return pending
    pending = pending - cooling_asins(closed_prs_path, now)
    pending = pending - source_waiting_asins(status_path, now=now)
    return pending - pick_excluded_asins(pending, now=now, **(pick_exclusion_paths or {}))


def ceiling_asins(
    articles_dir: str = "data/articles",
    queue_dir: str = QUEUE_DIR,
    status_path: str | None = None,
    now=None,
) -> set[str]:
    """12-rewrite-idle-fill の「全マーカーの天井」(上限の 2 倍) で数えるマーカー。

    = ``eligible_rewrite_asins`` から出典待ちを除いたもの (冷却中は数える)。
    出典待ちは見直しの期限 (数週間先) まで残り続けるので、数えると天井に張り付き、
    backlog に空きがあっても 12 が積まなくなる (実測 2026-12-23: 印 28 件のうち
    27 件が出典待ちで backlog=1。12-09 以降の 23 回のうち積んだのは 1 回)。
    """
    pending = eligible_rewrite_asins(articles_dir, queue_dir)
    return pending - source_waiting_asins(status_path, now=now)


def source_waiting_asins(status_path: str | None = None, now=None) -> set[str]:
    """K8 の記事レーンが出典待ちと記録し、見直しの期限がまだ来ていない ASIN (navi-brain#211)。

    記事レーンは出典の状態が待ちの商品を候補選びの前に外すので (writer_lane.not_due_asins)、
    その印は消化されずに上限の枠だけを埋める (冷却中と同じ形)。実測 2026-12-02: 印 17 件の
    うち 15 件が記事の点検で article_short (見直しは 12 月下旬) で、上限 12 に掛かっていた。
    読めないときは空集合 (除かない。上限は緩まない側に倒す)。
    """
    import source_status

    try:
        status = source_status.load(status_path or source_status.REPO_PATH)
        # 記事レーンは recheck_after を JST の日付で書く
        today = (now or datetime.now(timezone.utc)).astimezone(timezone(timedelta(hours=9))).date()
        return source_status.waiting_asins(status, today)
    except Exception:
        return set()


def pick_excluded_asins(
    asins: set[str],
    now=None,
    sessions_path: str | None = None,
    blocklist_path: str = "data/asin_blocklist.json",
    quarantine_path: str = "data/asin_quarantine.json",
    per_asin_root: str = "data/raw/per_asin",
) -> set[str]:
    """asins のうち、生成側の pick が #9239 以外の理由で外すもの (#11311)。

    ``article_pick.pick_from_repo`` が全プール共通で外すものと同じ:
      - FAILED が続く session の ASIN (#9410。``exclude_failing_sessions``。sessions_path
        の既定は環境変数 JULES_RECENT_SESSIONS。無ければ除かない)
      - blocklist (``load_blocklist``) と退避中 (``load_quarantine``)
      - ジャンル不一致 (``genre_gate.is_flagged_snapshot``)

    どれも生成側が pick しないので、マーカーは消化されずに上限の枠だけを埋める
    (#11304 の冷却中と同じ形)。判定に失敗したものは除かない (上限は緩まない側に倒す)。

    article_pick の警告は GITHUB_ACTIONS 下で標準出力に ``::warning::`` を出すが、
    ``--backlog-count`` は標準出力を数値として読まれるので標準エラーへ逃がす。
    """
    if not asins:
        return set()
    import contextlib
    import sys

    out = asins & listed_pick_exclusions(now, sessions_path, blocklist_path, quarantine_path)
    with contextlib.redirect_stdout(sys.stderr):
        try:
            import genre_gate

            out |= {a for a in asins if genre_gate.is_flagged_snapshot(per_asin_root, a)}
        except Exception:
            pass
    return out


def listed_pick_exclusions(
    now=None,
    sessions_path: str | None = None,
    blocklist_path: str = "data/asin_blocklist.json",
    quarantine_path: str = "data/asin_quarantine.json",
) -> set[str]:
    """``pick_excluded_asins`` のうち、候補を見ずに列挙できるもの (#11311)。

    = FAILED が続く session の ASIN ∪ blocklist ∪ 退避中。ジャンル不一致は ASIN ごとに
    snapshot を読むので含めない。12 の選定側 (``--list-pick-excluded``) が
    /tmp/excluded.txt に足して、03 が pick しない ASIN にマーカーを積まないために使う。
    それぞれ独立に読み、読めなかったものだけ除かない。
    """
    import contextlib
    import sys

    out: set[str] = set()
    with contextlib.redirect_stdout(sys.stderr):
        try:
            import article_pick as ap
        except Exception:
            return out
        for load in (lambda: ap.load_blocklist(blocklist_path),
                     lambda: ap.load_quarantine(quarantine_path),
                     lambda: ap.exclude_failing_sessions(
                         set(), path=sessions_path, now=now or datetime.now(timezone.utc))):
            try:
                out |= load()
            except Exception:
                pass
    return out


def cooling_asins(closed_prs_path: str | None = None, now=None) -> set[str]:
    """生成側の pick が #9239 で外している ASIN (冷却中 + 繰り返し close で人の判断待ち)。

    判定は ``article_pick.recently_failed`` そのもの (03 と同じ規則)。close 一覧が
    無い・読めないときは空集合 (何も除かない)。
    """
    path = closed_prs_path if closed_prs_path is not None else os.environ.get("CLOSED_ARTICLE_PRS", "")
    if not path:
        return set()
    try:
        with open(path, encoding="utf-8") as f:
            rows = json.load(f)
        import article_pick as ap

        cooling, stuck = ap.recently_failed(
            rows, now or datetime.now(timezone.utc), ap._third_party_fetched_at
        )
    except Exception:
        return set()
    return cooling | stuck


def is_generatable(asin: str) -> bool:
    """`03-invoke-jules` がこの ASIN の生成に**今**進むか (#5490 / #9199)。

    リライトの選定 (select_rewrite_targets) と生成の選定
    (invoke_jules_repoless.pick_candidates) が別々の適格性ルールを持っていたため、
    **生成できない ASIN をリライト対象に選び続ける**ループが起きていた:

      1. select_rewrite_targets が pre-v7 の最古から 12 件選ぶ
      2. idle-fill が prepend + マーカーを書き PR を作る
      3. pick_candidates が band=zero で defer → 生成されない
      4. マーカーが消えない → 1 に戻る (同じ 12 件)

    実測 (2026-08-18): キュー先頭の 12 件は band=zero が 11 件で、最古のマーカーは
    56 日・中央値 30 日ぶん滞留していた。

    #9199: 判定は生成側と同じ ``score_per_asin_info.should_defer`` にする。以前は
    band (zero/unfetched) だけを見ていて、生成側とずれていた (unfetched でも
    第三者 host が 2 件あれば生成側は通す / thin は第三者 0 件でも通していた)。
    ここで False でも「待ち」であって諦めではない。取り下げは
    ``sources_exhausted`` (収集しても揃わない) だけ。

    スコアリングが失敗したら **True を返す** (判定できないことを理由に候補を
    減らさない)。生成側の defer は独立に効くので、取りこぼしても二重に落ちるだけ。
    """
    try:
        import score_per_asin_info as sc
        return not sc.should_defer(sc.score_asin(asin))
    except Exception:
        return True


def sources_exhausted(asin: str) -> bool:
    """非販売ソースを収集しても揃わず、待っても生成されない ASIN か (#9199)。

    書き直し待ちは first-party と同じく「ソースが揃うまで待たせる」。待っている間は
    34-third-party-sources が先頭で集める。ここが True になるのは収集を試した後も
    足りないときだけで、そのマーカーは取り下げる (残すと #5490 のループに戻る)。

    スコアリングが失敗したら False (判定できないことを理由に取り下げない)。
    """
    try:
        import score_per_asin_info as sc
        return sc.sources_exhausted(sc.score_asin(asin))
    except Exception:
        return False


PER_ASIN_ROOT = "data/raw/per_asin"


def has_prompt_source(asin: str, per_asin_root: str = PER_ASIN_ROOT) -> bool:
    """`build_jules_prompt.py` がこの ASIN の商品データを組めるか。

    あちらは ``data/raw/amazon.json`` の該当エントリを見て、無ければ
    ``per_asin/<ASIN>/amazon.json`` に落ちる (両方無いと SystemExit)。リライト
    対象は前者に居ないのが常態なので、後者の有無が実質の前提になる。
    """
    return os.path.exists(os.path.join(per_asin_root, asin, "amazon.json"))


def gate_fails(old_slug: str, articles_dir: str = "data/articles") -> bool:
    """書き直す前の記事が、今の quality_gate の sources_v5 で不合格か (#4828)。

    読めない・v5 より前の記事 (sources_v5 の対象外)・判定の失敗は False (優先しないだけ)。
    """
    if not old_slug:
        return False
    try:
        with open(os.path.join(articles_dir, f"{old_slug}.json"), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return False
    try:
        try:
            from quality_gate import _is_legacy_article, check_sources_v5
        except ImportError:
            from scripts.quality_gate import _is_legacy_article, check_sources_v5
        if not isinstance(data, dict) or _is_legacy_article(data):
            return False
        return not check_sources_v5(data).passed
    except Exception as e:  # noqa: BLE001 — 並べ替えの材料なので、失敗で候補を止めない
        print(f"::warning::rewrite_queue.gate_fails({old_slug}) skipped: {e}", file=sys.stderr)
        return False


def pending_rewrite_candidates(
    articles_dir: str = "data/articles",
    queue_dir: str = QUEUE_DIR,
    per_asin_root: str = PER_ASIN_ROOT,
    limit: int | None = None,
) -> list[str]:
    """生成に回せるリライト待ち ASIN を、依頼が古い順に返す (#5490)。

    **なぜ必要か**: `eligible_rewrite_asins` は pick-asin の *除外* を外すだけで、
    候補プールそのものは ``data/raw/amazon.json`` の ``items[]`` から作られる。
    リライト対象は「既に記事がある古い ASIN」なので普段そこに居ない。idle-fill が
    prepend しても **日次の 01-fetch-products が amazon.json を作り直して消す**ため、
    候補に居られるのは数時間だけで、その窓の中でも新規 ASIN 60〜70 件と同じ確率で
    shuffle されるだけだった。

    実測 (2026-08-31): マーカー 172 件・消化 0 件、うち候補プールに居るもの 0 件。
    直近 14 日の merged PR を全部見ても、idle-fill 自身の PR 以外で対象 ASIN に
    触れたものは 1 件も無い。除外を外すだけでは届かない、が機構。

    そこで **候補として足す**側を用意する。呼び出し側 (03-invoke-jules の
    pick-asin / invoke_jules_repoless.pick_candidates) はこの戻り値を候補列の
    先頭寄りに、1 run あたりの上限つきで差し込む。上限を置くのは、待ち行列が
    新規記事のスロットを丸ごと食い潰さないため。

    並びは ``requested_at`` の昇順 (FIFO)。shuffle しないのは、消化順を決定的に
    して「毎回同じ 12 件を選び直して何も進まない」形に戻さないため。

    ただし **今の記事が sources_v5 で不合格のものを先に置く** (#4828・2026-12-17)。
    #12805 は選定 (どれを待ち行列に入れるか) で不合格の記事を先頭にしたが、消化が
    FIFO なので、後から入った不合格の記事は先に入った分 (約 20 件・1 日 1〜2 件の
    消化) の後ろで 1〜2 週間待っていた。不合格の中・合格の中はそれぞれ FIFO のまま。
    """
    ready: list[tuple[int, str, str]] = []
    for asin, marker in load_markers(queue_dir).items():
        old_slug = marker.get("old_slug", "") if isinstance(marker, dict) else ""
        if has_newer_body(asin, old_slug, articles_dir):
            continue  # 置き換えが着地済み = もう待っていない
        if not has_prompt_source(asin, per_asin_root):
            continue  # 素材が無い。生成に回しても prompt が組めない
        if not is_generatable(asin):
            continue  # 生成側が defer する (素材ゼロ・非販売ソース待ち)。待ちは 34 が集める
        requested_at = marker.get("requested_at", "") if isinstance(marker, dict) else ""
        ready.append((0 if gate_fails(old_slug, articles_dir) else 1, requested_at, asin))
    ready.sort()
    out = [asin for _, _, asin in ready]
    return out[:limit] if limit is not None and limit >= 0 else out


def deferred_markers(queue_dir: str = QUEUE_DIR) -> list[str]:
    """マーカーはあるが消化されようがない ASIN (収集しても非販売ソースが揃わない) を返す。

    #9199: 以前は生成側が defer する ASIN を全部返していたが、それだと収集前の
    「待てば揃う」マーカーまで取り下げていた (取り下げると 34 の収集対象からも外れ、
    永久に揃わない)。
    """
    return sorted(a for a in load_markers(queue_dir) if sources_exhausted(a))


def withdraw_deferred(queue_dir: str = QUEUE_DIR) -> list[str]:
    """消化されようがないマーカーを取り下げる (#5490 対処C / #9199)。

    対象は ``sources_exhausted`` (収集しても非販売ソースが揃わない) だけ。
    収集前で待っているマーカーは残す (34-third-party-sources が集める)。

    `cleanup_completed` は「新しい本体が着地したとき」だけ消すので、生成されない
    ASIN のマーカーは永久に残る。取り下げても**本体は消さない** — リライトを
    諦めるだけで、記事は今のまま配信され続ける (`cleanup_completed` が旧本体を
    消すのは置き換えが着地した後だけ、という #2711 の不変条件は保つ)。

    素材が埋まって非販売ソースが揃えば、次の選定で普通に選ばれ直す。
    """
    withdrawn = deferred_markers(queue_dir)
    for asin in withdrawn:
        path = marker_path(asin, queue_dir)
        if os.path.exists(path):
            os.remove(path)
    return withdrawn


def cleanup_completed(
    articles_dir: str = "data/articles",
    queue_dir: str = QUEUE_DIR,
    ledger_path: str = LEDGER_PATH,
) -> tuple[int, int]:
    """Remove stale old body + marker for rewrites whose new body has landed.

    Returns ``(files_removed, markers_cleared)``. Deletion fires ONLY when a
    newer body exists, so the old body is never removed before its replacement.

    amazon-navi-brain#39 Step 0-a: before removing the stale body, records
    ``{asin, old_slug, new_slug, completed_at, source: "cleanup"}`` to the
    rewrite ledger so ``scripts.audit_uniqueness`` can tell "this ASIN existed
    pre-v7 and was rewritten" apart from "this ASIN is brand new" even after
    the old slug is gone.
    """
    files_removed = 0
    markers_cleared = 0
    ledger_records: list[dict] = []
    for asin, marker in load_markers(queue_dir).items():
        old_slug = marker.get("old_slug", "") if isinstance(marker, dict) else ""
        if not has_newer_body(asin, old_slug, articles_dir):
            continue
        if not old_slug:
            # 本体が無い時点で書かれたマーカー (apply_rewrite_targets.write_markers の
            # old_slug=None)。本体が着地したらマーカーだけ消す。消す旧本体は無く、
            # リライトでもないので ledger にも書かない。以前はここで continue して
            # いたため、このマーカーは永久に残っていた。
            os.remove(marker_path(asin, queue_dir))
            markers_cleared += 1
            continue
        new_slug = newest_body_slug(asin, articles_dir)
        for suffix in (".json",) + _SIDECAR_SUFFIXES:
            stale = os.path.join(articles_dir, f"{old_slug}{suffix}")
            if os.path.exists(stale):
                os.remove(stale)
                files_removed += 1
        os.remove(marker_path(asin, queue_dir))
        markers_cleared += 1
        if new_slug:
            ledger_records.append({
                "asin": asin,
                "old_slug": old_slug,
                "new_slug": new_slug,
                "completed_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "source": "cleanup",
            })
    append_ledger(ledger_records, ledger_path)
    return files_removed, markers_cleared


def _load_json(path: str):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return None


def main() -> int:
    import argparse

    ap = argparse.ArgumentParser(description="Rewrite-queue maintenance (#2711).")
    ap.add_argument("--articles-dir", default="data/articles")
    ap.add_argument("--queue-dir", default=QUEUE_DIR)
    ap.add_argument("--ledger-path", default=LEDGER_PATH,
                     help="rewrite ledger jsonl path (amazon-navi-brain#39 Step 0-a)")
    ap.add_argument(
        "--cleanup",
        action="store_true",
        help="Remove stale old body + marker for rewrites whose new body landed. "
        "Safe: deletes only when a newer body already exists.",
    )
    ap.add_argument(
        "--withdraw-deferred",
        action="store_true",
        help="#5490 / #9199: 第三者ソースを収集しても非販売 2 件に届かないマーカーを取り下げる。"
        "本体は消さない (リライトを諦めるだけで記事は今のまま配信される)。",
    )
    ap.add_argument(
        "--list-eligible",
        action="store_true",
        help="Print ASINs still awaiting a fresh body (one per line).",
    )
    ap.add_argument(
        "--backlog-count",
        action="store_true",
        help="12-rewrite-idle-fill の待ち行列上限で数えるマーカーの件数だけを出す "
        "(#9239 / #11311 で pick から外れている ASIN を除く)。",
    )
    ap.add_argument(
        "--ceiling-count",
        action="store_true",
        help="12-rewrite-idle-fill の全マーカーの天井で数える件数だけを出す (出典待ちを除く)。",
    )
    ap.add_argument(
        "--closed-prs",
        default=None,
        help="--backlog-count で使う、マージされずに close された PR の JSON "
        "(既定は環境変数 CLOSED_ARTICLE_PRS)。",
    )
    ap.add_argument(
        "--list-cooling",
        action="store_true",
        help="#9239 で生成側の pick から外れている ASIN を 1 行ずつ出す (--closed-prs を使う)。",
    )
    ap.add_argument(
        "--list-source-waiting",
        action="store_true",
        help="navi-brain#211: K8 の記事レーンが出典待ち (見直し前) と記録した ASIN を 1 行ずつ出す。"
        "記事レーンは候補選びの前に外すので、12 の選定から外す。",
    )
    ap.add_argument(
        "--list-pick-excluded",
        action="store_true",
        help="#11311: 生成側の pick が全プール共通で外す ASIN (FAILED 続き・blocklist・退避中) を "
        "1 行ずつ出す。12 の選定から外すため。",
    )
    args = ap.parse_args()
    if args.list_source_waiting:
        for asin in sorted(source_waiting_asins()):
            print(asin)
        return 0
    if args.list_pick_excluded:
        for asin in sorted(listed_pick_exclusions()):
            print(asin)
        return 0
    if args.list_cooling:
        for asin in sorted(cooling_asins(args.closed_prs)):
            print(asin)
        return 0
    if args.ceiling_count:
        print(len(ceiling_asins(args.articles_dir, args.queue_dir)))
        return 0
    if args.backlog_count:
        # 呼び出し側は標準出力をそのまま数値として読むので、件数以外を出さない。
        print(len(backlog_asins(args.articles_dir, args.queue_dir, args.closed_prs)))
        return 0
    if args.cleanup:
        files, markers = cleanup_completed(args.articles_dir, args.queue_dir, args.ledger_path)
        print(f"[rewrite_queue] cleanup removed_files={files} cleared_markers={markers}")
    if args.withdraw_deferred:
        withdrawn = withdraw_deferred(args.queue_dir)
        print(f"[rewrite_queue] withdrew_deferred={len(withdrawn)}")
        if withdrawn:
            # 黙って消さない。ここに出る ASIN は「素材が無くてリライトできない記事」で、
            # 放置すると古いまま配信され続ける (#5490 案B の収集レーンの対象)。
            print(f"  withdrawn: {', '.join(withdrawn)}")
    if args.list_eligible:
        for asin in sorted(eligible_rewrite_asins(args.articles_dir, args.queue_dir)):
            print(asin)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
