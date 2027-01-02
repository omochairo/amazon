#!/usr/bin/env python3
"""K8 の記事レーン (navi-brain#170): Jules の代わりに agy に新記事を書かせ、合格分だけ PR にする。

Jules (03-invoke-jules.yml) は 2026-11-11 で終わった。このスクリプトは K8 の定時タスク
(\\k8\\navi_writer・正本は amazon-home-ops scripts/navi_writer.cmd) から 1 日 1 回呼ばれる。

    商品を選ぶ (article_pick.pick_from_repo = 03 と同じ規則)
     → 出典の事前確認 (A4): 候補ページを開いて抜粋を取り、商品名の語が強く一致した
       候補が quality_gate の数え方で別サイト 2 件以上あるか。無ければ書かない
     → jules-lock/<ASIN> を取る (A6: 03 と同じ方法。03 / 12 もこのロックを見て除外する)
     → プロンプト (build_jules_prompt.build_prompt(no_web=True)・抜粋は事前確認の結果を使い回す)
     → 書き手 (article_writer.write・agy の道具は read_file だけ = Web を使わせない, A3)
     → K8 の中で検査: スキーマ・quality_gate --strict --no-cert-fetch・URL の照合・道具の監査
     → 不合格なら検査の結果を渡して 1 回だけ書き直し (A5)
     → 合格分だけ PR (タイトルに ASIN)。あとは 04 の検証 → 05 の自動マージ (下流は変えない, Q6)

枠切れ (A8): agy が 429 を返したらその回はそこでやめ、`Resets in` まで (最大 24 時間) 次の回を
飛ばす。記事の側の 1 日の上限 (本数・呼び出し回数・トークン) で、Claude の調査で使う agy の
枠 (Gemini は共通の枠) を食い潰さない。

記録 (C1): <state>/ledger.jsonl に 1 行 1 イベント。`report` が直近の集計を private の
navi-brain の記録用 issue にコメントする。public の amazon (PR の本文・コミット) には
プロンプトの中身・抜粋・数値を書かない。プロンプト・書き手の出力は <state> (リポジトリの外) にだけ置く。

使い方 (cwd はリポジトリ直下。jules/ に navi-brain が要る):
    python scripts/writer_lane.py run --state-dir C:\\Users\\AIsys\\k8jobs\\navi-writer [--dry-run]
    python scripts/writer_lane.py report --state-dir ... --issue N [--post]

K8 の Python は 3.11 だが、runner (3.8) と同じく 3.8 で import できる書き方にしている。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    from source_rules import is_new_product, required_non_sales_sites
    import source_status
except ModuleNotFoundError:  # package 形式
    from scripts.source_rules import is_new_product, required_non_sales_sites
    from scripts import source_status

JST = dt.timezone(dt.timedelta(hours=9))
ASIN_RE = re.compile(r"B0[A-Z0-9]{8}")
URL_RE = re.compile(r"https?://[^\s\"'<>`\\]+")
URL_TRAIL = ".,)]」』、。）"
LOCK_PREFIX = "jules-lock/"
PR_TITLE = "[k8-writer] 記事生成: {asin}"
FAILED_TITLE = "[k8-writer] 不合格: {asin}"
# 出典が理由の不合格。この回数だけ続いた商品は、渡した出典を数に入れない (spent_sources)
SOURCE_FAIL_REASONS = {"quality_gate:sources_v5", "source_not_citable"}
SOURCE_FAIL_LIMIT = 2
# プロンプトの出典の候補のうち、書き手が使ってよいもの (次の行が「抜粋」で始まる)
OFFERED_RE = re.compile(r"^\s*- (https?://\S+).*\n\s+抜粋", re.M)
STATUS_BRANCH_PREFIX = "data/source-status-k8w-"
LISTING_BRANCH_PREFIX = "data/listing-checks-k8w-"
# 記事はあるが出典が足りない商品 (source_status の article_short) を 1 回で見直す上限 (候補供給 P1b)
ARTICLE_RECHECKS = 10
# 書き直しの枠 (--max-rewrites) より多く選んでおく数。事前チェックで出典不足と分かった商品の代わりに見る。
# 枠の数だけ選ぶと、出典不足の商品に当たった日は書き直しが 0 本になる (2026-12-23〜28 は 7 件が出典不足で 1 本)。
# 待ち 23 件のうち書けるのが 11 番目からだった (2026-12-29) ので、待ちをひととおり見られる数にする。
# 出典不足だった商品は 30 日候補から外れるので、毎日この数を開くわけではない
REWRITE_SPARES = 22
# 2026-12-20 に hydrogen-high から替えた (費用が安い。同じプロンプト 2 本で検査はどちらも 100 点)
DEFAULT_MODEL = "gemini-helium-high"
# 出品の見比べのモデルの既定 (listing_review.LISTING_MODEL と同じ。枠の関門で見るためにここにも置く。
# 一致はテストが確かめる)
LISTING_MODEL_FALLBACK = "gemini-helium-low"
# 出典不足で外した ASIN を選び直さない日数。素材 (34 / 57 の事前収集) は日次で増えるので短めにする
SKIP_SOURCES_DAYS = 3
# 過去に出典不足で外した商品の探し直し (backfill_sources) に使う時間の上限 (分)
BACKFILL_MINUTES = 20
# 枠切れの待ちの上限 (Resets in が長くても、小さな依頼は通ることがある: agy MCP の 2026-10-16 実測)
QUOTA_WAIT_DEFAULT_S = 6 * 3600
QUOTA_WAIT_MAX_S = 24 * 3600
FEEDBACK_MAX = 4000
GATE_LINE_MAX = 300
SIDECAR_SUFFIXES = (".enrichment.json", ".quality.json", ".seo.json")


# ---------------------------------------------------------------- 外の世界 (テストで差し替える)

class Env:
    """gh / git / python のサブプロセス・Web 取得・書き手・時計をまとめる。テストは偽物を渡す。"""

    def __init__(self, repo_slug="omochairo/amazon", runner=None, fetch=None, writer=None,
                 clock=None, python=None, listing_screen=None, photos=None):
        self.repo_slug = repo_slug
        self._listing_screen = listing_screen
        self._runner = runner or subprocess.run
        self.fetch = fetch  # None なら source_pages.fetch_page (build_jules_prompt の既定)
        self._writer = writer
        self._photos = photos
        self._clock = clock
        self.python = python or sys.executable
        self.spent = {}  # 出典で繰り返し落ちた商品 (spent_sources)。cmd_run が台帳から入れる
        self.facts_off = False  # 点の事実を読む AI が応答しなかった回は、残りの記事で呼ばない

    def now(self):
        return self._clock() if self._clock else dt.datetime.now(dt.timezone.utc)

    def run(self, argv, input_text=None, timeout=600):
        return self._runner(argv, input=input_text, capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=timeout)

    def gh(self, args, input_text=None):
        return self.run(["gh"] + list(args), input_text=input_text)

    def gh_json(self, args):
        r = self.gh(args)
        if r.returncode != 0:
            return None
        try:
            return json.loads(r.stdout or "null")
        except ValueError:
            return None

    def listing_screen(self):
        """出品の見比べの 1 段目 (Gemini Decision)。鍵が無ければ None。"""
        if self._listing_screen is not None:
            return self._listing_screen()
        import listing_review
        return listing_review.screen_from_env()

    def write(self, prompt, **kw):
        if self._writer:
            return self._writer(prompt, **kw)
        import article_writer
        return article_writer.write(prompt, **kw)

    def photos(self, asin, dest, limit):
        """書き手に見せる商品写真を dest に置き、パスを返す。取れなければ空 (写真なしで書く)。"""
        if self._photos:
            return self._photos(asin, dest, limit)
        if self._writer:
            return []  # 偽の書き手を渡したテストでは Web に出ない
        try:
            import build_jules_prompt as bjp
            import product_photos
            return product_photos.fetch(bjp._amazon_item(asin), dest, limit)
        except (Exception, SystemExit) as e:  # noqa: BLE001
            print(f"warning: photos unavailable: {type(e).__name__}", file=sys.stderr)
            return []


# ---------------------------------------------------------------- 台帳

def iso(t):
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_ts(s):
    try:
        t = dt.datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)


def jst_day(t):
    return t.astimezone(JST).strftime("%Y-%m-%d")


class Ledger:
    def __init__(self, state_dir, run_id, env):
        self.path = Path(state_dir) / "ledger.jsonl"
        self.run_id = run_id
        self.env = env

    def add(self, event, **fields):
        now = self.env.now()
        row = {"ts": iso(now), "jst_date": jst_day(now), "run_id": self.run_id, "event": event}
        row.update(fields)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        return row


def read_ledger(state_dir):
    path = Path(state_dir) / "ledger.jsonl"
    rows = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        pass
    return rows


def tokens_of(usage):
    usage = usage or {}
    total = usage.get("total_tokens")
    if isinstance(total, (int, float)):
        return int(total)
    return int((usage.get("input_tokens") or 0) + (usage.get("output_tokens") or 0))


def day_usage(rows, day, dry_run):
    """その JST 日の書き手の呼び出し回数・トークン・出した本数 (dry-run は合格数)。"""
    calls = tokens = done = 0
    for r in rows:
        if r.get("jst_date") != day:
            continue
        ev = r.get("event")
        if ev == "write":
            calls += 1
            tokens += int(r.get("tokens") or 0)
        elif ev == "pr" and not dry_run:
            done += 1
        elif ev == "pass" and dry_run:
            done += 1
    return calls, tokens, done


# ---------------------------------------------------------------- 関門 (枠切れ・1 日の上限)

def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def quota_gate(state_dir, model, now, mcp_quota_path=None):
    """書いてはいけない理由 (枠切れの待ち) を返す。無ければ ""。"""
    until = (read_json(Path(state_dir) / "quota_until.json", {}) or {}).get("until") or 0
    if until > now.timestamp():
        return f"lane quota wait until {iso(dt.datetime.fromtimestamp(until, dt.timezone.utc))}"
    if mcp_quota_path is None:
        mcp_quota_path = Path(os.environ.get("LOCALAPPDATA", "")) / "agy" / "quota.json"
    mcp = read_json(mcp_quota_path, {}) or {}
    blocked = mcp.get(model) if isinstance(mcp, dict) else None
    if isinstance(blocked, (int, float)) and blocked > now.timestamp():
        return f"agy MCP recorded quota for {model} until {iso(dt.datetime.fromtimestamp(blocked, dt.timezone.utc))}"
    return ""


def mark_quota(state_dir, now, reset_s):
    wait = min(int(reset_s or QUOTA_WAIT_DEFAULT_S), QUOTA_WAIT_MAX_S)
    until = now.timestamp() + wait
    path = Path(state_dir) / "quota_until.json"
    path.write_text(json.dumps({"until": until, "set_at": iso(now), "reset_s": reset_s}), encoding="utf-8")
    return until


# ---------------------------------------------------------------- 候補の選び方 (03 と同じ規則)

def article_asins(articles_dir="data/articles"):
    out = set()
    for p in Path(articles_dir).glob("*.json"):
        if p.name.endswith(SIDECAR_SUFFIXES):
            continue
        m = ASIN_RE.search(p.name)
        if m:
            out.add(m.group(0))
    return out


def open_pr_asins(env):
    rows = env.gh_json(["pr", "list", "-R", env.repo_slug, "--state", "open", "--limit", "300",
                        "--json", "title"])
    if rows is None:
        raise RuntimeError("gh pr list (open) failed: cannot exclude in-flight ASINs")
    return {a for r in rows for a in ASIN_RE.findall(str(r.get("title") or ""))}


def locked_asins(env):
    r = env.gh(["api", f"repos/{env.repo_slug}/git/matching-refs/heads/{LOCK_PREFIX}",
                "--jq", ".[].ref"])
    if r.returncode != 0:
        raise RuntimeError("gh api matching-refs failed: cannot see jules-lock/")
    return {a for a in ASIN_RE.findall(r.stdout or "")}


def recent_skips(rows, now, days=SKIP_SOURCES_DAYS):
    since = now - dt.timedelta(days=days)
    out = set()
    for r in rows:
        if r.get("event") == "extra_search" and r.get("ok"):
            out.discard(r.get("asin"))  # 外した後で、別の検索で出典が届いた
        if r.get("event") == "skip_sources" and r.get("asin"):
            t = parse_ts(r.get("ts"))
            if t and t >= since:
                out.add(r["asin"])
    return out


def is_source_failure(row):
    return row.get("event") == "failed" and bool(SOURCE_FAIL_REASONS & set(row.get("reasons") or ()))


def spent_sources(rows, state_dir):
    """出典が理由で SOURCE_FAIL_LIMIT 回以上落ちた商品と、書き手に渡し済みの出典。

    戻り値は {asin: {"offered": 渡した URL の集合, "cited": 最後の記事が出典に挙げた URL の集合}}。
    日数で戻すと同じ出典でまた落ちる (B00000IU6Z は同じ出典のまま 11-23 と 12-14 に落ちた) ので、
    渡していない出典が届くまで書かせない (usable_sources)。記事の PR が出たら数え直す。
    """
    fails = {}
    for r in rows:
        if r.get("event") == "pr":
            fails.pop(r.get("asin"), None)
        elif r.get("asin") and is_source_failure(r):
            fails.setdefault(r["asin"], []).append(r)
    out = {}
    for asin, rs in fails.items():
        if len(rs) < SOURCE_FAIL_LIMIT:
            continue
        offered = set()
        for r in rs:
            if "offered" in r:
                offered |= {normalize_url(u) for u in r["offered"]}
                continue
            try:  # 渡した出典を台帳に残す前の行。その回のプロンプトから読む
                text = (Path(state_dir) / "runs" / str(r.get("run_id")) / asin
                        / "prompt.txt").read_text(encoding="utf-8", errors="replace")
                offered |= {normalize_url(u) for u in OFFERED_RE.findall(text)}
            except OSError:
                pass
        if offered:  # 何を渡したか分からなければ、今までどおり日数で待たせる
            out[asin] = {"offered": offered, "cited": {normalize_url(u) for u in rs[-1].get("cited") or ()}}
    return out


def usable_sources(env, asin, checked, need):
    """事前チェックの結果 (4 つ組) から、渡しても記事にならなかった出典を除く。

    書き手が出典に挙げたページは残すが、それだけでは要るサイト数に届かせない (最大 need - 1 サイト)。
    渡していないページが 1 つも無ければ、必ず「足りない」になる。
    """
    spent = getattr(env, "spent", {}).get(asin)
    if not spent:
        return checked
    import quality_gate
    cand, excerpts, citable, _ = checked

    def sites_of(urls):
        return quality_gate._non_sales_sites([{"url": u} for u in urls])

    fresh = [u for u in citable if normalize_url(u) not in spent["offered"]]
    kept = []
    for u in citable:
        if u not in fresh and normalize_url(u) in spent["cited"] and len(sites_of(kept + [u])) < need:
            kept.append(u)
    good = [u for u in citable if u in fresh or u in kept]
    return cand, excerpts, good, sites_of(good)


def write_closed_rows(env, rows, state_dir):
    """#9239 の冷却に、台帳の不合格 (書き直しても落ちた) を「マージされずに閉じた PR」として足す。

    出典で繰り返し落ちた商品 (env.spent) の出典の不合格は足さない。日数でなく、新しい出典が
    届いたかで止める (届いた日に書ける)。
    """
    closed = env.gh_json(["pr", "list", "-R", env.repo_slug, "--state", "closed",
                          "--search", "is:unmerged sort:updated-desc", "--limit", "300",
                          "--json", "title,closedAt"])
    out = list(closed) if isinstance(closed, list) else []
    for r in rows:
        if r.get("event") == "failed" and r.get("asin") and not (
                r["asin"] in env.spent and is_source_failure(r)):
            out.append({"title": FAILED_TITLE.format(asin=r["asin"]), "closedAt": r.get("ts")})
    path = Path(state_dir) / "closed_article_prs.json"
    path.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    return path, closed is not None


def not_due_asins(status, today, candidates_of=None):
    """出典の状態で、今は見直さない (事前チェックで開かない) ASIN (候補供給 P1b, §4.2・§4.3)。

    候補選びの前に「記事がある」と同じ除外に足すので、キーワード枠・ランキング枠・first-party 枠・
    書き直し待ちのどれから来ても同じ判定になる。今の候補 URL に前回開いていない URL があれば外さない。

    待ちの状態は source_status.WAIT_STATES と同じにする (article_short を含む)。以前は
    insufficient / waiting_new だけで、記事の点検で article_short になった書き直し待ちの商品が
    候補に残り、process の due() で毎回 skip_status になって書き直しの枠 (--max-rewrites) を
    空振りしていた (2026-11-26 以降の書き直し 0 本の原因。navi-brain#211)。
    """
    if not status:
        return set()
    if candidates_of is None:
        import build_jules_prompt as bjp

        def candidates_of(asin):
            return known_targets(bjp.source_candidates(asin, no_web=True))
    out = set()
    for asin, e in status.items():
        if not isinstance(e, dict) or e.get("state") not in source_status.WAIT_STATES:
            continue
        ra = source_status._date(e.get("recheck_after"))
        if ra is None or today >= ra:
            continue  # 期限が来た: 見直す
        try:
            urls = candidates_of(asin)
        except Exception:  # noqa: BLE001,S112 — 候補が組めない商品は外す (どのみち書けない)
            urls = []
        if not source_status.due(e, urls, today)[0]:
            out.add(asin)
    return out


def pick(env, rows, state_dir, run_id, forced, max_rewrites=0, exclude=()):
    """候補を選ぶ。max_rewrites > 0 なら書き直し待ち (rewrite_queue) を最大その件数、先頭に置く。

    書き直し (navi-brain#170 B1) は 03 と同じ方式: 待ち行列に印 (12-rewrite-idle-fill が
    元の title・商品名を rewrite_identity に記録済み) がある商品だけを、新しい日付の記事
    ファイルとして書く。古い記事ファイルは本番に載った後で 12 の --cleanup が消し、
    rewrite_ledger に記録する。印の無い既存記事は選ばない (元の title が記録されないため)。
    """
    if forced:
        import picture_book_trial as pbt  # navi-brain#278: 試しの本は台帳に pool を残し、記事のある本は書かない
        todo = set(pbt.without_article())
        return [{"asin": a, "pool": pbt.POOL if pbt.is_trial(a) else "", "source_keyword": None}
                for a in forced if not pbt.is_trial(a) or a in todo]
    existing = article_asins()
    pending = set()
    if max_rewrites > 0:
        # 03 と同じく、書き直し待ちは「記事がある」除外から外して候補に戻す。進行中の
        # 二重 pick (open PR・ロック) の除外はその後で足す
        import rewrite_queue
        pending = set(rewrite_queue.eligible_rewrite_asins("data/articles"))
        existing -= pending
    existing |= open_pr_asins(env) | locked_asins(env) | recent_skips(rows, env.now()) | set(exclude)
    path, _ = write_closed_rows(env, rows, state_dir)
    os.environ["CLOSED_ARTICLE_PRS"] = str(path)
    os.environ["REWRITE_PICKS_PER_RUN"] = str(max(0, int(max_rewrites)))
    os.environ.pop("JULES_RECENT_SESSIONS", None)
    import article_pick
    origins = article_pick.pick_from_repo(existing, run_id)
    # article_pick は書き直しをランキングの後に置く。このレーンは 1 日 1 回なので、先頭に
    # 回さないと上限 (本数) に届いた時点で書き直しまで来ない
    rewrites = [o for o in origins if o.get("pool") == "rewrite-queue"]
    # 上限を超えた書き直し待ちは、12 が amazon.json に足した商品として別の枠 (pool 無し) で
    # 候補に残ることがある。そこから書くと --max-rewrites を超え、出自台帳にも載らないので外す
    rest = [o for o in origins if o.get("pool") != "rewrite-queue" and o.get("asin") not in pending]
    return rewrites + rest


def worth_effort(asin, cluster=False) -> bool:
    """枠の余りや別の検索を使ってよい商品か (navi-brain#301・K 2026-12-30)。

    新しい商品と、まとめページに載せる予定の商品だけ。古い商品は、売れ筋・需要から選んでも公開後
    45 日の検索クリックが無作為に選んだ商品と変わらなかった。
    """
    return bool(cluster) or is_new_product(asin)


def open_cluster_asins(env, exclude=()):
    """まとめの予定表に当たる未記事の商品 {ASIN: 予定の key}。読めなければ空。"""
    try:
        import cluster_plan
        today = env.now().astimezone(JST).date()
        return dict(cluster_plan.backlog_asins(
            cluster_plan.open_clusters(cluster_plan.load(), today), today, exclude=exclude))
    except Exception:  # noqa: BLE001 — 予定表が読めなくても今までどおり
        return {}


def backlog_origins(env, rows, origins, exclude, cap, status=None, closed_path=None, intent=None):
    """出典が揃った未記事の商品 (sourced_backlog) を候補の形で返す (navi-brain#170 D1)。

    pick と同じものを外す: 既存記事・open PR・ロック・直近の出典不足・出典の状態が待ち
    (exclude)・マージされずに close された直後 (#9239)・今回の候補。
    出典の状態 (status) か台帳にある商品は、まだ見ていない商品の後ろに回す。
    """
    import article_pick
    import sourced_backlog
    ex = (article_asins() | open_pr_asins(env) | locked_asins(env)
          | recent_skips(rows, env.now()) | set(exclude) | {o["asin"] for o in origins})
    # #9239 の冷却。closed_path は pick が write_closed_rows で書いたファイル
    ex = article_pick.exclude_recently_failed(ex, path=str(closed_path) if closed_path else None)
    # navi-brain#287: 先に素材を頼んだ在庫。届いた商品を先頭に、まだの商品は枠を使わせずに外す
    # 売れ筋・需要の新しい商品 (intent) は早く書くほうが効くので待たせない (navi-brain#301)
    intent = {a: e["pool"] for a, e in (intent or {}).items()}
    got, waiting = ahead_split(status, dt.date.fromisoformat(jst_day(env.now())))
    ex |= waiting - set(intent)
    try:
        import genre_gate

        def genre_flagged(a):
            return genre_gate.is_flagged_snapshot("data/raw/per_asin", a)
    except Exception:  # noqa: BLE001 — 判定できなければ外さない (article_pick と同じ)
        genre_flagged = None
    try:
        import score_per_asin_info as scorer
    except Exception:  # noqa: BLE001
        scorer = None
    try:  # navi-brain#211 R0: 同じ商品の別出品 (既存記事・今回の候補と同じ商品) を外す
        import same_product_guard
        same_product = same_product_guard.make_checker(
            same_product_guard.build_index(), decider=same_product_guard.decider_from_env())
        for o in origins:
            same_product.claim(o["asin"])
    except Exception:  # noqa: BLE001 — 判定できなければ外さない (article_pick と同じ)
        same_product = None
    # navi-brain#218 C4: まとめの予定表に当たる商品 (目標の記事数に届いていない予定) を先に
    cluster_of = open_cluster_asins(env, exclude=ex)

    def wanted(a):
        if a in intent:
            return 1
        return 0 if worth_effort(a, a in cluster_of) else None

    # 予定の急ぐ順 (backlog_asins の並び)。集合で渡すと、出典の揃った商品の多い急がない予定が枠を取る
    order = {k: i for i, k in enumerate(dict.fromkeys(cluster_of.values()))}
    prefer = {a: order[k] for a, k in cluster_of.items()}
    prefer.update(dict.fromkeys(got, -1))  # 素材が届いた在庫を、急ぐ予定よりも先に
    asins = sourced_backlog.candidates(
        ex, cap, blocked=article_pick.load_blocklist() | article_pick.load_quarantine(),
        genre_flagged=genre_flagged, scorer=scorer, same_product=same_product,
        checked=set(status or ()) | {r["asin"] for r in rows if r.get("asin")}, prefer=prefer,
        named=sourced_backlog.named_sites, ready=extra_ready(status) | got, wanted=wanted)
    # cluster: どの予定から出た記事かを出自台帳に残す (pool は sourced-backlog のまま)
    # 売れ筋・需要の商品は元の選び方のまま残す (成績を選び方ごとに比べるため)
    return [{"asin": a, "pool": intent.get(a, sourced_backlog.POOL), "source_keyword": None,
             **({"cluster": cluster_of[a]} if a in cluster_of else {})} for a in asins]


# ---------------------------------------------------------------- 出典の事前確認 (A4)

def precheck(asin, fetch, cand=None, page_blocks=None):
    import build_jules_prompt as bjp
    import quality_gate
    cand = cand if cand is not None else bjp.source_candidates(asin, no_web=True)
    targets = bjp.excerpt_targets(cand)
    excerpts = bjp._fetch_excerpts(asin, targets, fetch=fetch, page_blocks=page_blocks) if targets else {}
    citable = bjp.citable_urls(cand, excerpts)
    sites = quality_gate._non_sales_sites([{"url": u} for u in citable])
    return cand, excerpts, citable, sites


def known_targets(cand):
    """出典の状態に記録・比較する候補 URL。別の検索で見つけた URL (extra) は入れない。

    出典の状態は public のリポジトリに出るため。比較の側だけに残すと毎回「新しい候補が増えた」に
    見えて見直しが止まらないので、記録と比較の両方でこれを使う。
    """
    import build_jules_prompt as bjp
    extra = cand.get("extra") or ()
    return [u for u in bjp.excerpt_targets(cand) if u not in extra]


def extra_search(env, ledger, searcher, asin, checked, need, stats, new_product=False, page_blocks=None):
    """出典が足りない商品を別の検索で探し直す。checked と戻り値は precheck の 4 つ組。

    通った URL は state_dir に残り、source_candidates が候補に足す (プロンプトと URL の照合にも届く)。
    失敗しても元の結果を返す。
    """
    import build_jules_prompt as bjp
    import quality_gate
    cand, excerpts, citable, sites = checked
    if (searcher is None or len(sites) >= need or bjp._trial_book(asin)
            or not searcher.engines_due(asin, new_product)):
        return checked
    opened = dict(excerpts)
    good = list(citable)

    def check(new):
        urls = [u for u, _ in new]
        opened.update(bjp._fetch_excerpts(asin, urls, fetch=env.fetch, page_blocks=page_blocks))
        passed = bjp.citable_urls({"third": new, "prior": [], "extra": set(urls), "asin": asin}, opened)
        spent = getattr(env, "spent", {}).get(asin)
        if spent:  # 渡し済みのページをもう一度見つけても、届いたことにしない
            passed = [u for u in passed if normalize_url(u) not in spent["offered"]]
        good.extend(passed)
        return set(passed), len(quality_gate._non_sales_sites([{"url": u} for u in good])) >= need

    try:
        res = searcher.search(asin, bjp.excerpt_targets(cand), check, new_product)
        if res is None:
            return checked
        if not res["engines"]:  # どの検索も失敗した。調べたことにしない (次の回にまた引く)
            ledger.add("extra_search", asin=asin, ok=False, sites=len(sites), need=need, **res)
            return checked
        cand = bjp.source_candidates(asin, no_web=True)
        citable = bjp.citable_urls(cand, opened)
        sites = quality_gate._non_sales_sites([{"url": u} for u in citable])
        cand, opened, citable, sites = usable_sources(env, asin, (cand, opened, citable, sites), need)
    except Exception as e:  # noqa: BLE001 — 探し直しが落ちても、足りない商品として今までどおり扱う
        ledger.add("error", asin=asin, stage="extra_search", error=type(e).__name__)
        return checked
    ok = len(sites) >= need
    stats["extra_searched"] = stats.get("extra_searched", 0) + 1
    stats["extra_ok"] = stats.get("extra_ok", 0) + int(ok)
    ledger.add("extra_search", asin=asin, ok=ok, sites=len(sites), need=need, **res)
    return cand, opened, citable, sites


# ---------------------------------------------------------------- ロック (03 と同じ)

class LockSession:
    def __init__(self, env):
        self.env = env
        self._base = None
        self.held = set()

    def _main(self):
        if self._base is None:
            slug = self.env.repo_slug
            sha = self.env.gh(["api", f"repos/{slug}/git/refs/heads/main", "--jq", ".object.sha"])
            tree = self.env.gh(["api", f"repos/{slug}/git/commits/{(sha.stdout or '').strip()}",
                                "--jq", ".tree.sha"]) if sha.returncode == 0 else sha
            if sha.returncode != 0 or tree.returncode != 0:
                raise RuntimeError("could not read main for jules-lock")
            self._base = ((sha.stdout or "").strip(), (tree.stdout or "").strip())
        return self._base

    def acquire(self, asin):
        sha, tree = self._main()
        ts = iso(self.env.now())
        body = json.dumps({"message": f"jules-lock {asin}", "tree": tree, "parents": [sha],
                           "author": {"name": "github-actions", "email": "actions@github.com", "date": ts},
                           "committer": {"name": "github-actions", "email": "actions@github.com", "date": ts}})
        c = self.env.gh(["api", "-X", "POST", f"repos/{self.env.repo_slug}/git/commits",
                         "--input", "-", "--jq", ".sha"], input_text=body)
        commit = (c.stdout or "").strip()
        if c.returncode != 0 or not commit:
            return False
        r = self.env.gh(["api", "-X", "POST", f"repos/{self.env.repo_slug}/git/refs",
                         "-f", f"ref=refs/heads/{LOCK_PREFIX}{asin}", "-f", f"sha={commit}"])
        if r.returncode != 0:
            return False
        self.held.add(asin)
        return True

    def release(self, asin):
        if asin not in self.held:
            return
        self.env.gh(["api", "-X", "DELETE", f"repos/{self.env.repo_slug}/git/refs/heads/{LOCK_PREFIX}{asin}"])
        self.held.discard(asin)

    def keep(self, asin):
        """PR を出した: ロックは 05 が自動マージを掛けるときに外す (06 も 1 時間で回収する)。"""
        self.held.discard(asin)

    def release_all(self):
        for a in list(self.held):
            self.release(a)


# ---------------------------------------------------------------- 検査

def normalize_url(u):
    u = u.strip()
    while u and u[-1] in URL_TRAIL:
        u = u[:-1]
    try:
        p = urlparse(u)
        host = (p.hostname or "").lower()
        port = f":{p.port}" if p.port else ""
    except ValueError:
        return u
    q = f"?{p.query}" if p.query else ""
    return f"{p.scheme.lower()}://{host}{port}{p.path.rstrip('/')}{q}"


def urls_in_text(text):
    return {normalize_url(m) for m in URL_RE.findall(text or "")}


def _strings(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for v in obj.values():
            for s in _strings(v):
                yield s
    elif isinstance(obj, list):
        for v in obj:
            for s in _strings(v):
                yield s


def is_amazon_dp(url, asin):
    try:
        p = urlparse(url)
    except ValueError:
        return False
    host = (p.hostname or "").lower()
    return (host == "amazon.co.jp" or host.endswith(".amazon.co.jp")) and f"/dp/{asin}" in p.path


def is_sale_source(src):
    """販売ページか。ホストで見る (quality_gate._is_sales_source は URL の部分一致なので、
    クエリに amazon.co.jp を含む第三者の URL まで販売扱いになり、抜粋の照合をすり抜ける)。"""
    import quality_gate
    import source_sites
    host = source_sites.host_of(str(src.get("url") or ""))
    if not host:
        return False
    return source_sites.is_retail(host) or any(host == h or host.endswith("." + h)
                                               for h in quality_gate._SALES_PAGE_HOSTS)


def check_urls(article, asin, allowed, citable):
    """プロンプトに無い URL・抜粋で確かめていない非販売の出典を拾う (A3)。"""
    fails = []
    bad = []
    for s in _strings(article):
        for raw in URL_RE.findall(s):
            if is_amazon_dp(raw, asin):
                continue
            if normalize_url(raw) not in allowed:
                bad.append(raw)
    if bad:
        uniq = list(dict.fromkeys(bad))
        fails.append(("url_not_in_prompt", "プロンプトに無い URL がある (使えるのはプロンプトにある URL だけ): "
                      + ", ".join(uniq[:8])))
    citable_n = {normalize_url(u) for u in citable}
    not_citable = []
    for src in article.get("sources") or []:
        if not isinstance(src, dict):
            continue
        url = str(src.get("url") or "")
        if not url or is_amazon_dp(url, asin) or is_sale_source(src):
            continue
        if normalize_url(url) not in citable_n:
            not_citable.append(url)
    if not_citable:
        fails.append(("source_not_citable", "非販売の出典は「抜粋」が付いた候補からだけ選ぶ。抜粋の無い出典: "
                      + ", ".join(not_citable[:8])))
    return fails


def run_gate(env, article, asin, today):
    """スキーマと quality_gate を 04 と同じ条件 (cert の出典本文の取得も含む) で K8 の中で回す。"""
    fails = []
    score = None
    with tempfile.TemporaryDirectory() as tmp:
        f = Path(tmp) / f"{today}-{asin}.json"
        f.write_text(json.dumps(article, ensure_ascii=False, indent=2), encoding="utf-8")
        r = env.run([env.python, "scripts/validate_json.py", "--json", str(f),
                     "--schema", "data/schema/article.schema.json"])
        if r.returncode != 0:
            tail = ((r.stdout or "") + (r.stderr or "")).strip().splitlines()[-6:]
            fails.append(("schema", " / ".join(line[:GATE_LINE_MAX] for line in tail) or "schema failed"))
        g = env.run([env.python, "scripts/quality_gate.py", "--src", tmp + os.sep,
                     "--posts", "hugo/content/posts/", "--schema", "data/schema/article.schema.json",
                     "--strict"])
        out = (g.stdout or "") + (g.stderr or "")
        m = re.search(r"score=(\d+)", out)
        if m:
            score = int(m.group(1))
        if g.returncode != 0:
            reasons = [line.strip()[2:] for line in out.splitlines() if line.startswith("    - ")]
            if not reasons:
                reasons = [out.strip()[-GATE_LINE_MAX:] or f"exit {g.returncode}"]
            for line in reasons:
                name = line.split(":", 1)[0].strip()
                fails.append((f"quality_gate:{name}", line[:GATE_LINE_MAX]))
    return fails, score


def check_article(env, wr, asin, today, allowed, citable):
    fails = []
    art = wr.article
    if wr.web_calls:
        fails.append(("web_calls", f"書き手が Web を使った ({wr.web_calls} 回)。Web は使えない"))
    if art.get("slug") != f"{today}-{asin}" or not str(art.get("date") or "").startswith(today):
        fails.append(("slug_date", f"slug は {today}-{asin}、date は {today} で始める"))
    fails.extend(check_urls(art, asin, allowed, citable))
    gate_fails, score = run_gate(env, art, asin, today)
    fails.extend(gate_fails)
    return fails, score


def feedback_text(fails):
    body = "\n".join(f"- {name}: {msg}" for name, msg in fails)
    head = ("前回の出力は次の自動検査で不合格になった。全部直して、記事 JSON の全体を出し直す。"
            "プロンプトに無い URL・抜粋の無い出典は足さない。\n")
    return (head + body)[:FEEDBACK_MAX]


# ---------------------------------------------------------------- PR

PR_BODY = """K8 の記事レーン（k8-writer）が生成した記事です。navi-brain#170。

- 書き手: {backend} / {model}（Web は使わせていない）
- K8 での検査: スキーマ・quality_gate --strict（score {score}）・出典 URL の照合 合格
- 書き直し: {rewrites} 回
"""


def git(env, *args):
    return env.run(["git"] + list(args))


FETCH_WAITS = (5, 10, 15)  # 秒。fetch の失敗のあとに待つ長さ (合わせて 4 回試す)


def fetch_main(env):
    """origin/main を取り直す。K8 のレーンは worktree が別でも参照は 1 つのクローンで共有していて、
    同じ時刻に始まる別のジョブと fetch がぶつかると、負けた側が「cannot lock ref」(exit 1) で落ちる
    (amazon-home-ops#361)。勝った側が参照を進め終えるので、少し待ってやり直せば通る。"""
    for wait in FETCH_WAITS + (None,):
        r = git(env, "fetch", "origin", "main")
        if r.returncode == 0:
            return
        if wait is not None:
            time.sleep(wait)
    raise RuntimeError(f"git fetch failed: {(r.stderr or '').strip()[:300]}")


def fresh_branch(env, branch):
    """最新の origin/main からブランチを切る (run は 1 時間を超えうるので毎回 fetch する)。"""
    fetch_main(env)
    r = git(env, "switch", "-C", branch, "origin/main")
    if r.returncode != 0:
        raise RuntimeError(f"git switch failed: {(r.stderr or '').strip()[:300]}")


def back_to_main(env, branch, paths=()):
    """作業ツリーを origin/main に戻す。途中で落ちたときの書きかけ・追跡外のファイルも消す。"""
    git(env, "switch", "--discard-changes", "--detach", "origin/main")
    for rel in paths:
        git(env, "clean", "-fq", "--", rel)
    git(env, "branch", "-D", branch)


FACTS_ONE_S, FACTS_REST_S, FACTS_REST_LIMIT = 240, 900, 40
FACTS_GLOB = ":(glob)data/raw/per_asin/*/play_facts.json"   # 同じフォルダのほかの取得物は触らない


def read_play_facts(env, asin):
    """点に使う事実 (navi-brain#293) を読み、できたファイルのパスを返す。読めなければ空。

    記事の PR は止めない。読めなかった分は毎日の状態の PR (score_evidence) が拾う。
    1 品で 1 回だけ、上限 4 分。AI が応答しない回は、残りの記事では呼ばない (10 本でも待ちは 4 分まで)。
    """
    if env.facts_off:
        return ""
    try:
        r = env.run([env.python, "scripts/play_facts.py", "fill", "--asin", asin], timeout=FACTS_ONE_S)
        failed = r.returncode != 0
    except Exception as e:  # noqa: BLE001 — 時間切れなど
        failed = True
        print(f"play_facts failed: {type(e).__name__}", file=sys.stderr)
    rel = f"data/raw/per_asin/{asin}/play_facts.json"
    made = os.path.exists(rel)
    env.facts_off = failed or not made      # 答えが崩れて何も残らないときも、次の記事で待たない
    return rel if made else ""


def score_evidence(env):
    """点の材料の取りこぼしを拾う (navi-brain#293)。触ったパスを返す。

    記事レーン以外が出した記事・読めなかった記事の事実と、作り手の台帳 (実店舗での扱い・JAN・
    会社の実績)・賞の一覧と受賞の印の増えた分。会員の名簿と賞の一覧は 30 日に 1 回だけ取り直す。
    """
    paths = []
    jobs = [("official_lists", "update", (), "data/official_lists.json", 120),
            ("awards", "update", (), "data/awards", 180)]
    if not env.facts_off:
        jobs.append(("play_facts", "fill", ("--limit", str(FACTS_REST_LIMIT)), FACTS_GLOB, FACTS_REST_S))
    # 受賞の印は遊びの事実 (ゲームか) を、作り手の台帳は賞の一覧を使うので、この順に回す
    jobs += [("award_match", "refresh", ("--no-ai",) if env.facts_off else (), "data/award_marks.json", 480),
             ("maker_evidence", "refresh", (), "data/maker_evidence.json", 120)]
    for name, cmd, extra, path, limit in jobs:
        try:
            r = env.run([env.python, f"scripts/{name}.py", cmd, *extra], timeout=limit)
            if r.returncode:
                print(f"{name} failed: {(r.stderr or '').strip()[-200:]}", file=sys.stderr)
        except Exception as e:  # noqa: BLE001 — 途中まで読めた分は 1 品 1 ファイルで残る
            print(f"{name} failed: {type(e).__name__}", file=sys.stderr)
        if git(env, "status", "--porcelain", "--", path).stdout.strip():
            paths.append(path)
    return paths


def create_pr(env, asin, today, article, meta, state_dir):
    stamp = env.now().astimezone(JST).strftime("%Y%m%d%H%M")
    branch = f"add-article-{asin}-k8w-{stamp}"
    rel = f"data/articles/{today}-{asin}.json"
    facts = ""
    try:
        fresh_branch(env, branch)
        with open(rel, "w", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(article, ensure_ascii=False, indent=2))
        facts = read_play_facts(env, asin)
        for args in (("add", "--", rel, *([facts] if facts else [])),
                     ("commit", "-m", f"data(article): {asin} の記事を追加 (k8-writer)"),
                     ("push", "-u", "origin", branch)):
            r = git(env, *args)
            if r.returncode != 0:
                raise RuntimeError(f"git {args[0]} failed: {(r.stderr or r.stdout or '').strip()[:300]}")
        body = Path(state_dir) / "pr_body.md"
        body.write_text(PR_BODY.format(**meta), encoding="utf-8")
        r = env.gh(["pr", "create", "-R", env.repo_slug, "--base", "main", "--head", branch,
                    "--title", PR_TITLE.format(asin=asin), "--body-file", str(body)])
        if r.returncode != 0:
            raise RuntimeError(f"gh pr create failed: {(r.stderr or '').strip()[:300]}")
        url = (r.stdout or "").strip().splitlines()[-1] if (r.stdout or "").strip() else ""
        return url, branch
    finally:
        back_to_main(env, branch, (rel, f"data/raw/per_asin/{asin}/play_facts.json"))


def record_origin(env, prs, run_id, state_dir):
    """#4964 の出自台帳 (03 と同じ data/analytics/asin_origin.jsonl) を 1 本の PR で足す。"""
    rows = [{"asin": p["asin"], "pool": p["pool"], "source_keyword": p.get("source_keyword"),
             **({"cluster": p["cluster"]} if p.get("cluster") else {}),
             # #4841 A: 情報量監査が「書いた時点で素材を渡したか」で群を分ける
             **({"experience_in_prompt": bool(p["experience_in_prompt"]),
                 "experience_generated_at": p.get("experience_generated_at")}
                if "experience_in_prompt" in p else {}),
             # navi-brain#185 U3: Muse の購入者の声を書く前に渡したか
             **({"voices_in_prompt": bool(p["voices_in_prompt"])} if "voices_in_prompt" in p else {})}
            for p in prs if p.get("pool")]
    if not rows:
        return ""
    inp = Path(state_dir) / "origin_input.jsonl"
    inp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    branch = f"data/asin-origin-k8w-{run_id}"
    try:
        fresh_branch(env, branch)
        r = env.run([env.python, "scripts/record_asin_origin.py", "--input", str(inp),
                     "--workflow", "k8-article-writer", "--run-id", f"k8w-{run_id}",
                     "--out", "data/analytics/asin_origin.jsonl"])
        if r.returncode != 0:
            raise RuntimeError(f"record_asin_origin failed: {(r.stderr or '').strip()[:300]}")
        # 題に k8-writer を入れない (63 の見張りと report は「k8-writer in:title」で記事 PR を探す)
        title = f"data(analytics): ASIN origin ledger (k8w-{run_id})"
        for args in (("add", "--", "data/analytics/asin_origin.jsonl"), ("commit", "-m", title),
                     ("push", "-u", "origin", branch)):
            r = git(env, *args)
            if r.returncode != 0:
                raise RuntimeError(f"git {args[0]} failed")
        r = env.gh(["pr", "create", "-R", env.repo_slug, "--base", "main", "--head", branch,
                    "--title", title, "--body",
                    "#4964 観察項目3 用の出自台帳 append (K8 の記事レーン, navi-brain#170)。記録するだけで、比率計算はしない。"])
        if r.returncode != 0:
            raise RuntimeError("gh pr create failed")
        url = (r.stdout or "").strip().splitlines()[-1]
        env.gh(["pr", "merge", "--auto", "--squash", "--delete-branch", url, "-R", env.repo_slug])
        return url
    finally:
        back_to_main(env, branch)


# navi-brain#211 L3: 型違いへの言及が無い記事を書き直しの待ちに積む量。待ちのうち今書ける
# (出典の状態が待ちでない) 印がこの数になるまで足す。記事レーンの余り枠 (1 日 5〜8 本) を
# 1 日で使い切れる量。天井は 12-rewrite-idle-fill と同じ 2 つ: 出典待ちを除いた印が 24 (上限 12 の
# 2 倍)、全部の印が 96 (同 8 倍)。全部の印を 24 で切ると、数週間残る出典待ちの印 (2026-12-30 は
# 62 件中 50 件) だけで天井に届き、何も積まなくなる。
SERIES_REWRITE_READY = 6
SERIES_REWRITE_MARKER_CEILING = 24
SERIES_REWRITE_ALL_MARKERS_CEILING = 96


def series_rewrite_picks(status, articles_dir="data/articles", queue_dir=None,
                         ready_target=SERIES_REWRITE_READY,
                         ceiling=SERIES_REWRITE_MARKER_CEILING, impressions=None, clock=None,
                         all_ceiling=SERIES_REWRITE_ALL_MARKERS_CEILING):
    """書き直しの待ちに足す、型違いへの言及が無い記事 (navi-brain#211 L3)。

    待ちの印のうち今書けるもの (``consumable``) が ``ready_target`` 未満なら、その差の分だけ
    ``series_rewrite.rewrite_candidates`` の先頭から、今書ける商品を選ぶ。今書けるとは、
    出典の状態が待ちでない (source_status.waiting_asins)・商品データがある・生成側が待たせない
    (rewrite_queue.pending_rewrite_candidates と同じ has_prompt_source / is_generatable)・
    生成側が pick しない (blocklist 等) でないこと。書けない商品を積むと、印が消化されずに
    枠だけを埋め、取り下げと積み直しを繰り返す (#5490 の形)。
    """
    import rewrite_queue
    import select_rewrite_targets
    import series_rewrite

    queue_dir = queue_dir or rewrite_queue.QUEUE_DIR
    # 記事レーンは recheck_after を JST の日付で書く
    today = (clock or (lambda: dt.datetime.now(dt.timezone.utc)))().astimezone(JST).date()
    waiting = source_status.waiting_asins(status or {}, today)

    cooling = rewrite_queue.cooling_asins()

    def consumable(asin):
        return (asin not in waiting and asin not in cooling and rewrite_queue.has_prompt_source(asin)
                and rewrite_queue.is_generatable(asin)
                and not rewrite_queue.pick_excluded_asins({asin}))

    markers = rewrite_queue.load_markers(queue_dir)
    pending = rewrite_queue.eligible_rewrite_asins(articles_dir, queue_dir)
    ready = [a for a in pending if consumable(a)]
    room = min(ready_target - len(ready), ceiling - len(pending - waiting), all_ceiling - len(markers))
    if room <= 0:
        return []
    if impressions is None:
        impressions = select_rewrite_targets.page_impressions()
    picks = []
    for asin in series_rewrite.rewrite_candidates(articles_dir, impressions, set(markers) | waiting):
        if not consumable(asin):
            continue
        picks.append(asin)
        if len(picks) >= room:
            break
    return picks


def close_old_prs(env, prefix, branch, why):
    """同じファイルを触る前の回の PR が開いたままなら閉じる (2 本並ぶと衝突して止まる)。"""
    old = env.gh_json(["pr", "list", "-R", env.repo_slug, "--state", "open", "--search",
                       f"head:{prefix}", "--json", "number,headRefName"]) or []
    for pr in old:
        head = str(pr.get("headRefName") or "")
        if head.startswith(prefix) and head != branch:
            env.gh(["pr", "close", str(pr["number"]), "-R", env.repo_slug, "--delete-branch",
                    "--comment", f"{branch} に置き換え ({why})"])


def review_listings(env, ledger, args, run_id, state_dir):
    """商品名だけで照合した楽天・Yahoo の出品を AI に見比べさせ、台帳を足す PR を出す。

    台帳に「同じ商品」と入るまで価格は出ない (scripts/listing_review.py)。新しい組は 1 日 20 ほどで、
    呼び出しは 1〜2 回。記事で枠を使い切る前に済ませるため、記事より先に回す。
    """
    import listing_review
    import market_prices
    branch = LISTING_BRANCH_PREFIX + run_id
    try:
        fresh_branch(env, branch)
        market_prices.load_listing_checks.cache_clear()
        market_prices.load_listing_rejects.cache_clear()
        pairs = listing_review.pending()
        if not pairs:
            ledger.add("listing_review", pending=0)
            return "", {}
        usage = []
        # 見比べは記事の書き手より軽いモデルで足りる (#13111)。1 段目の Decision は鍵があるときだけ
        listing_model = getattr(args, "listing_model", None) or listing_review.LISTING_MODEL
        screen = env.listing_screen()

        def write(prompt):
            wr = env.write(prompt, workdir=str(Path(state_dir) / "ws"), backend=args.backend, model=listing_model,
                           timeout_s=600, instruction=listing_review.INSTRUCTION)
            usage.append(tokens_of(wr.usage))
            return wr

        rows, res = listing_review.review(pairs, write, jst_day(env.now()), by=listing_model,
                                          screen=screen, max_llm=args.max_listings)
        reset_s = res.pop("reset_s", None)
        if res["error"] == "quota":
            mark_quota(state_dir, env.now(), reset_s)
            ledger.add("quota", reset_s=reset_s, stage="listing_review")
        doc = listing_review.load_ledger()
        added = listing_review.add_rows(doc, rows)
        url = ""
        if added:
            listing_review.save_ledger(doc)
            title = f"data(prices): 楽天・Yahoo の出品の見比べ {added} 組 (k8w-{run_id})"
            for a in (("add", "--", listing_review.LEDGER_PATH), ("commit", "-m", title),
                      ("push", "-u", "origin", branch)):
                r = git(env, *a)
                if r.returncode != 0:
                    raise RuntimeError(f"git {a[0]} failed: {(r.stderr or '').strip()[:300]}")
            close_old_prs(env, LISTING_BRANCH_PREFIX, branch, "入らなかった組は見比べ直した")
            r = env.gh(["pr", "create", "-R", env.repo_slug, "--base", "main", "--head", branch, "--title", title,
                        "--body", "商品名だけで照合した出品を、題名を見比べて同じ商品か確かめた結果 "
                        "(scripts/listing_review.py)。「同じ商品」の組だけが確認済みの価格になる。\n\n"
                        f"同じ {res['same']}・別の商品 {res['other']}・決められない {res['unsure']}"
                        f" (うち Gemini Decision で決めた組 {res['decided_by_decision']}・agy {listing_model} に聞いた組 {res['asked']})"])
            if r.returncode != 0:
                raise RuntimeError(f"gh pr create failed: {(r.stderr or '').strip()[:300]}")
            url = (r.stdout or "").strip().splitlines()[-1]
            env.gh(["pr", "merge", "--auto", "--squash", "--delete-branch", url, "-R", env.repo_slug])
        ledger.add("listing_review", pending=len(pairs), left=len(pairs) - added, tokens=sum(usage), url=url, **res)
        return url, res
    finally:
        back_to_main(env, branch, (listing_review.LEDGER_PATH,))


def publish_status(env, run_id, state_dir, status):
    """出典の状態を data/source_status.json に入れる PR を出す (候補供給 P1b, §4.1)。

    K8 の state_dir の写しが正。origin/main の写しと ASIN ごとに新しい方を合わせて書く。
    writable_article (記事の出典が足りなかったが今は届く) の商品には、書き直しの待ちの印と
    元の題 (apply_rewrite_targets と同じ方法) を同じ PR で付ける。状態は累積なので、前の回の
    PR が開いたままなら閉じて作り直す (同じファイルを触る PR が 2 本並ぶと衝突して止まる)。
    """
    branch = STATUS_BRANCH_PREFIX + run_id
    try:
        fresh_branch(env, branch)
        merged = source_status.merge(source_status.load(source_status.REPO_PATH), status)
        source_status.save(source_status.REPO_PATH, merged)
        paths = [source_status.REPO_PATH]
        marks = sorted(a for a, e in merged.items()
                       if isinstance(e, dict) and e.get("state") == "writable_article")
        if marks:
            import apply_rewrite_targets
            import rewrite_identity
            import rewrite_queue
            todo = [a for a in marks if not os.path.exists(rewrite_queue.marker_path(a))
                    and rewrite_queue.newest_body_slug(a)]
            if todo:
                apply_rewrite_targets.write_markers(todo, "data/articles", rewrite_queue.QUEUE_DIR,
                                                    rewrite_identity.LEDGER_PATH)
                paths += [rewrite_queue.QUEUE_DIR, rewrite_identity.LEDGER_PATH]
        # navi-brain#211 L3: 型違いに触れていない記事を、今書ける待ちが少ない分だけ足す
        try:
            series = series_rewrite_picks(merged, clock=env.now)
            if series:
                import apply_rewrite_targets
                import rewrite_identity
                import rewrite_queue
                apply_rewrite_targets.write_markers(series, "data/articles", rewrite_queue.QUEUE_DIR,
                                                    rewrite_identity.LEDGER_PATH)
                paths += [rewrite_queue.QUEUE_DIR, rewrite_identity.LEDGER_PATH]
                print(f"series rewrite marks: {' '.join(series)}")
        except Exception as e:  # noqa: BLE001 — 足せなくても出典の状態の PR は出す
            # 途中で落ちても、書けた印 (1 件 1 ファイル) と台帳の行 (1 行ずつ追記) はそれぞれ
            # 正しい形なので戻さない。待ちに入るのが少なくなるだけ
            print(f"series rewrite picks failed: {e}", file=sys.stderr)
            paths += [p for p in ("data/rewrite_queue", "data/analytics/rewrite_identity.jsonl")
                      if os.path.exists(p)]
        paths += score_evidence(env)
        r = git(env, "add", "--", *paths)
        if r.returncode != 0:
            raise RuntimeError("git add failed")
        if git(env, "diff", "--cached", "--quiet").returncode == 0:
            return ""
        title = f"data(analytics): source status (k8w-{run_id})"
        for a in (("commit", "-m", title), ("push", "-u", "origin", branch)):
            r = git(env, *a)
            if r.returncode != 0:
                raise RuntimeError(f"git {a[0]} failed")
        close_old_prs(env, STATUS_BRANCH_PREFIX, branch, "状態は累積")
        r = env.gh(["pr", "create", "-R", env.repo_slug, "--base", "main", "--head", branch,
                    "--title", title, "--body",
                    "K8 の記事レーンの出典の状態 (候補供給 P1b)。記事はあるが出典が足りなかった商品で、"
                    "今は引用できる出典が届くものは書き直しの待ちに入れる。"
                    "同じシリーズの型違いがあるのに選び方の節で触れていない記事も、"
                    "今書ける待ちが少ない分だけ入れる (navi-brain#211 L3)。"
                    "知育スコアの材料 (作り手の台帳・読んでいない記事の事実) の増えた分も入れる (navi-brain#293)。"])
        if r.returncode != 0:
            raise RuntimeError("gh pr create failed")
        url = (r.stdout or "").strip().splitlines()[-1]
        env.gh(["pr", "merge", "--auto", "--squash", "--delete-branch", url, "-R", env.repo_slug])
        return url
    finally:
        # 途中で落ちたときに、追跡外の印・初めての状態ファイルを作業ツリーに残さない
        # (残ると次の回の候補選びが読む)
        back_to_main(env, branch, ("data/rewrite_queue", source_status.REPO_PATH, FACTS_GLOB))


# ---------------------------------------------------------------- run

def save(dirpath, name, text):
    dirpath.mkdir(parents=True, exist_ok=True)
    (dirpath / name).write_text(text, encoding="utf-8")


def write_once(env, ledger, prompt, asin, attempt, args, state_dir, previous=None, feedback=None,
               photos=()):
    extra = {"images": [str(p) for p in photos]} if photos else {}
    wr = env.write(prompt, workdir=str(Path(state_dir) / "ws"), backend=args.backend,
                   model=args.model, timeout_s=args.timeout, previous_text=previous, feedback=feedback,
                   **extra)
    ledger.add("write", asin=asin, attempt=attempt, ok=wr.ok, error=wr.error,
               tokens=tokens_of(wr.usage), secs=round(wr.secs, 1), web_calls=wr.web_calls,
               model=wr.model, conversation_id=wr.conversation_id, photos=len(photos))
    return wr


def checked_urls(cand, excerpts=None):
    """記録する「見た候補 URL」。今の候補全部 (抜粋の取得上限で開かなかった分・リンク切れも含む)。

    見直しのきっかけは「この一覧に無い URL が候補に増えたこと」なので、開かなかった分や
    リンク切れ (次の回も候補に残る) を外すと、毎回「増えた」に見えて見直しが止まらない。
    """
    return known_targets(cand)


def recheck_articles(env, ledger, args, status, today, stats):
    """記事はあるが出典が足りない商品 (article_short) を見直す (候補供給 P1b, 仕様 §10.6)。

    今の判定で引用できる出典が要るサイト数に届いたら writable_article にする。書き直しの待ちの印は
    publish_status が付ける。事前チェックの上限 (--max-prechecks) の残りの中で、最大 ARTICLE_RECHECKS 件。
    """
    import build_jules_prompt as bjp
    today_d = dt.date.fromisoformat(today)
    n = 0
    for asin, e in sorted(status.items()):
        if n >= ARTICLE_RECHECKS or stats["prechecked"] >= args.max_prechecks:
            break
        if not isinstance(e, dict) or e.get("state") != "article_short":
            continue
        cand = bjp.source_candidates(asin, no_web=True)
        if not source_status.due(e, known_targets(cand), today_d)[0]:
            continue
        n += 1
        stats["prechecked"] += 1
        need = required_non_sales_sites(asin)
        cand, excerpts, citable, sites = usable_sources(env, asin, precheck(asin, env.fetch, cand), need)
        row = source_status.record(status, asin, sites=len(sites), need=need,
                                   checked_urls=checked_urls(cand, excerpts), today=today_d,
                                   new_product=need < 2, has_article=True)
        ledger.add("article_recheck", asin=asin, sites=len(sites), need=need, state=row["state"])


def backfill_sources(env, ledger, searcher, status, today, stats, minutes=BACKFILL_MINUTES, intent=None):
    """過去に出典不足で外した商品を、余った回数で別の検索に掛ける。

    届いた商品は状態が writable (記事があれば writable_article) になり、次の回の候補に戻る
    (backlog_origins の ready)。売れ筋・需要の新発売 → 新発売 → 新しく調べた未記事 → 出典の足りない記事の順。
    古い未記事は、まとめの予定に当たる商品だけ (worth_effort)。
    """
    import article_pick
    import sourced_backlog
    if searcher is None:
        return
    today_d = dt.date.fromisoformat(today)
    order = {"waiting_new": 0, "insufficient": 1, "article_short": 2}
    rows = [(a, e) for a, e in status.items() if isinstance(e, dict) and e.get("state") in order]
    rows.sort(key=lambda x: x[1].get("checked_at") or "", reverse=True)
    rows.sort(key=lambda x: (order[x[1]["state"]], x[0] not in (intent or {})))
    clusters = open_cluster_asins(env)
    try:  # 本家が扱う商品は、古くても cmd_run と同じく別の検索を使う
        import article_pick
        first_party = set(article_pick.load_first_party_pool())
    except Exception:  # noqa: BLE001 — 読めなければ例外なしで進める
        first_party = set()
    blocked = article_pick.load_blocklist() | article_pick.load_quarantine()
    end = env.now() + dt.timedelta(minutes=minutes)
    for asin, e in rows:
        if searcher.left <= 0 or env.now() >= end or not searcher.engines():
            break
        has_article = e["state"] == "article_short"
        new = e["state"] == "waiting_new"
        if asin in blocked or not searcher.engines_due(asin, new):
            continue
        if not has_article and not (
                asin in first_party or worth_effort(asin, asin in clusters)):
            continue
        if not has_article and sourced_backlog._fetched_at("data/raw/per_asin", asin) is None:
            continue  # 商品データが無い・出品終了。出典が届いても書けない
        try:
            need = required_non_sales_sites(asin)
            before = usable_sources(env, asin, precheck(asin, env.fetch), need)
            after = extra_search(env, ledger, searcher, asin, before, need, stats, new)
        except Exception as ex:  # noqa: BLE001 — 1 商品の失敗で残りを止めない
            ledger.add("error", asin=asin, stage="backfill", error=type(ex).__name__)
            continue
        if after is before and len(before[3]) < need:
            continue  # 引けなかった。状態 (見直しの期限) は動かさない
        source_status.record(status, asin, sites=len(after[3]), need=need,
                             checked_urls=checked_urls(after[0], after[1]), today=today_d,
                             new_product=need < 2, has_article=has_article)


def extra_ready(status):
    """別の検索で出典が届いた、まだ記事の無い ASIN。"""
    import extra_source_search
    store = extra_source_search.load(os.environ.get(extra_source_search.SOURCES_ENV))
    return {a for a, r in store.items() if isinstance(r, dict) and r.get("sources")
            and isinstance((status or {}).get(a), dict) and status[a].get("state") == "writable"}


# ---------------------------------------------------------------- 体験談素材 (#4841)

# build_jules_prompt.build_prompt が per_asin の JSON を同梱するときの見出し
EXPERIENCE_MARK = "--- per_asin/experience.json ---"
# 素材が無い商品を書く前に待つ日数。マイニング (amazon-home-ops 23、毎日 02:30 JST) は、
# 記事レーン (同じく 02:30) が見送った翌日の回に掘り、その PR が入った後の回で書く
MATERIAL_WAIT_DAYS = 2
# 1 回の実行で見送る上限。入れた日に候補のほとんどが見送りになり、記事 PR が 48 時間
# 出ない (63 の見張りが赤くなる) のを避ける。待ちが明けた商品は翌々日に先頭へ戻る
MATERIAL_WAIT_MAX = 8
# 在庫 (急がない商品) の pool。新発売扱い (need < 2) でも素材を待つ (navi-brain#287。2026-12-14〜26 に
# 素材無しで書いた 67 本のうち 47 本が、新発売扱いで待たせなかった商品で、その半分が在庫だった)
MATERIAL_WAIT_POOLS = ("sourced-backlog", "cluster")

# 在庫の素材を、書く順番が来る前に頼んでおく (navi-brain#287)。記事の約 6 割 (2026-12-14〜26 の 138 本中
# 79 本) は在庫から書いている。頼んでまだ書いていない在庫が STOCK_AHEAD 件になるまで、1 回に
# STOCK_AHEAD_CHECKS 件まで事前チェックする (1 件 約 2 秒・AI は使わない・通るのは約 3 割)
STOCK_AHEAD = 60
STOCK_AHEAD_CHECKS = 60
STOCK_AHEAD_MINUTES = 6       # 03:30 に依頼を積む前に、状態の PR が main に入るように切り上げる
STOCK_AHEAD_WAIT_DAYS = 14    # これを過ぎたら素材が無くても、在庫の順番が来たときに書く

MAX_TOKENS = 1500000  # 1 日の上限 (run と due で同じ値を使う)
# その日の全部の回 (候補選びから) を始める時刻 (JST)。最後の回は、素材のために空けた枠を放す。
# 間の時刻は、素材が届いた商品だけを書く (cmd_due・navi-brain#287)
FULL_SLOTS = ((2, 30), (10, 30))
# 全部の回かどうかを due の終了コードで伝える (navi_writer.cmd が読む。0 は「全部の回・枠を空ける」)
DUE_FULL_HOLD, DUE_NOTHING, DUE_ARRIVED, DUE_FULL = 0, 10, 11, 12
# 素材が届いた商品を今日もう試した印。同じ商品で 30 分おきに起き続けないために見る
ARRIVED_TRIED = ("lock_busy", "error", "failed", "skip_sources", "skip_status", "arrived_skip")


def experience_info(asin, per_dir="data/raw/per_asin"):
    """(使える snippet がある, generated_at)。build_jules_prompt._experience_note と同じ条件。"""
    try:
        with open(os.path.join(per_dir, asin, "experience.json"), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return False, None
    if not isinstance(data, dict):
        return False, None
    import experience_rejects
    snippets = experience_rejects.drop_rejected(asin, data).get("snippets")
    return bool(isinstance(snippets, list) and snippets), data.get("generated_at")


def voices_info(asin, today=None, hugo_dir="hugo/data/voices", per_dir="data/raw/per_asin"):
    """Muse の購入者の声を書き手に渡せるか (navi-brain#185 U3)。build_jules_prompt._voices_note と同じ条件。"""
    import build_jules_prompt as bjp
    return bjp.voices_material(asin, today=today, hugo_dir=hugo_dir, per_dir=per_dir) is not None


def has_writer_material(asin, today=None):
    """体験談素材 (マイニングの experience.json) か Muse の購入者の声のどちらかがある。

    #4841 B の待ちは「素材が無いので 1 回だけ見送る」もので、Muse の声も素材として数える
    (navi-brain#185 U3: 見送った商品は Muse にも口コミを頼む。先に届いた方で書く)。
    """
    return experience_info(asin)[0] or voices_info(asin, today=today)


def material_arrived(status, today_d):
    """素材を待っている間に素材が届いた ASIN (頼んだ順)。待ちの期限を待たずに書く (navi-brain#287)。"""
    out = []
    for asin, e in (status or {}).items():
        if (source_status.material_waiting(e, today_d) and e.get("state") in source_status.MATERIAL_STATES
                and not e.get("material_ahead")
                and has_writer_material(asin, today=today_d.isoformat())):
            out.append((str(e.get("material_requested")), asin))
    return [a for _, a in sorted(out)]


def material_held(status, today_d):
    """今日見送って、まだ素材が届いていない商品の数。この数だけその日の枠を空けておく。"""
    today = today_d.isoformat()
    return sum(1 for asin, e in (status or {}).items()
               if source_status.material_waiting(e, today_d) and e.get("material_requested") == today
               and e.get("state") in source_status.MATERIAL_STATES and not e.get("material_ahead")
               and not has_writer_material(asin, today=today))


def ahead_split(status, today_d):
    """先に頼んだ在庫のうち (素材が届いた ASIN, まだ待っている ASIN)。待ちが明けた商品はどちらにも入れない。"""
    got, waiting = set(), set()
    for asin, e in (status or {}).items():
        if (source_status.material_waiting(e, today_d) and e.get("material_ahead")
                and e.get("state") in source_status.MATERIAL_STATES):
            (got if has_writer_material(asin, today=today_d.isoformat()) else waiting).add(asin)
    return got, waiting


def ahead_writable(env, asins, intent=None):
    """先に頼んだ在庫のうち、順番が来れば書く見込みのある ASIN。

    backlog_origins の決まりのうち、件数の多い 2 つ (書く価値・公開済み) だけを見る。

    頼んだ後に書く相手の決まりが変わる (navi-brain#301) か、本の記事が公開されると、書かない商品が
    STOCK_AHEAD の枠に待ちの期限まで残る。2027-01-02 は 60 件のうち 44 件がそうだった。
    """
    articles = {p.name for p in Path("data/articles").glob("*.json")}
    clusters = open_cluster_asins(env)
    return {a for a in asins
            if (a in (intent or {}) or worth_effort(a, a in clusters))
            and not any(n.endswith(f"-{a}.json") for n in articles)}


def ahead_wait_over(entry, asin, origin, today_d):
    """先に頼んだ在庫が、在庫以外の候補 (ランキング・検索語など) に入ったとき、もう書いてよいか。

    在庫の長い待ち (STOCK_AHEAD_WAIT_DAYS) は急がない商品のためのもの。通常の候補なら普通の待ちに
    合わせる: 新発売 (need < 2) は待たない・ほかは頼んだ日から MATERIAL_WAIT_DAYS 日。
    """
    if not entry.get("material_ahead") or origin.get("pool") in MATERIAL_WAIT_POOLS:
        return False
    asked = dt.date.fromisoformat(entry["material_requested"])
    return required_non_sales_sites(asin) < 2 or today_d >= asked + dt.timedelta(days=MATERIAL_WAIT_DAYS)


def stock_ahead(env, ledger, args, rows, status, exclude, today, stats, closed_path=None, seen=(), intent=None):
    """これから書く在庫の出典を先に確かめ、通った商品の素材を頼んでおく (navi-brain#287)。

    頼むのは記事レーンの素材待ちと同じ印 (source_status.request_material) なので、Muse への依頼と
    マイニングはそのまま動く。書く順番 (backlog_origins) が来たときに素材が届いていれば待たずに書ける。
    seen: この回に扱った商品。同じ商品の色違いに頼まない (記事はまだ main に無い)。
    """
    import build_jules_prompt as bjp
    today_d = dt.date.fromisoformat(today)
    got, waiting = ahead_split(status, today_d)
    held = len(got) + len(waiting)
    if held:
        keep = ahead_writable(env, got | waiting, intent)
        got, waiting = got & keep, waiting & keep
    want = args.stock_ahead - len(got) - len(waiting)
    if want <= 0:
        return
    end = env.now() + dt.timedelta(minutes=STOCK_AHEAD_MINUTES)
    asked = {a for a, e in status.items() if isinstance(e, dict) and e.get("material_requested")}
    checks = 0
    for o in backlog_origins(env, rows, [{"asin": a} for a in sorted(seen)], set(exclude) | asked, STOCK_AHEAD_CHECKS, status,
                             closed_path=closed_path, intent=intent):
        if want <= 0 or checks >= STOCK_AHEAD_CHECKS or env.now() >= end:
            break
        asin = o["asin"]
        if has_writer_material(asin, today=today):
            continue  # もう素材がある。順番が来たら書ける
        checks += 1
        try:
            need = required_non_sales_sites(asin)
            cand, excerpts, _, sites = usable_sources(
                env, asin, precheck(asin, env.fetch, bjp.source_candidates(asin, no_web=True)), need)
            entry = source_status.record(
                status, asin, sites=len(sites), need=need, checked_urls=checked_urls(cand, excerpts),
                today=today_d, new_product=need < 2,
                first=source_status.first_seen(asin, cached=status.get(asin), use_git=need < 2))
        except Exception as e:  # noqa: BLE001 — 1 商品の失敗で残りを止めない
            ledger.add("error", asin=asin, stage="stock_ahead", error=type(e).__name__)
            continue
        if len(sites) < need:
            continue
        source_status.request_material(entry, today_d, STOCK_AHEAD_WAIT_DAYS, o.get("pool") or "", ahead=True)
        want -= 1
        stats["stock_ahead"] = stats.get("stock_ahead", 0) + 1
    ledger.add("stock_ahead", checked=checks, asked=stats.get("stock_ahead", 0),
               arrived=len(got), waiting=len(waiting) + stats.get("stock_ahead", 0),
               stale=held - len(got) - len(waiting))


def _same_product_checker():
    """同じ商品の別出品を見分ける関数 (navi-brain#211 R0)。作れなければ None (外さない)。"""
    try:
        import same_product_guard
        return same_product_guard.make_checker(
            same_product_guard.build_index(), decider=same_product_guard.decider_from_env())
    except Exception:  # noqa: BLE001 — 判定できなければ外さない (article_pick と同じ)
        return None


def material_origins(status, today_d, origins, busy, per_dir="data/raw/per_asin",
                     checker=_same_product_checker, arrived=(), arrived_only=False, allowed=None):
    """素材が届いた商品 (arrived) と、素材の待ちが明けた商品を候補の先頭に戻す (#4841 B)。

    届いた商品が先。arrived_only なら、待ちが明けただけの商品は戻さない。

    既に候補にあればその候補を先頭へ移す。無ければ見送ったときの出自で候補を作る。
    busy (記事がある・open PR・ロック・出典の状態が待ち・直近の出典不足・blocklist/quarantine・
    マージされずに close された直後) の商品は戻さない (書き直しは pick が拾う)。書きに行った商品は
    process が待ちの印を外すので、書き損じても翌日また先頭に戻ることはない。

    候補に無い商品を戻すときは、既存記事・今の候補と同じ商品 (色違いなど) でないかを見る。
    待っている間に別の色の記事ができることがあり、pick を通らないここだけ素通りしていた。
    checker はその判定を作る関数 (戻す商品があるときだけ呼ぶ)。
    allowed: 在庫から選んだ商品 (sourced-backlog) を戻してよいか。None なら全部戻す (navi-brain#301)。
    """
    ready = list(arrived)
    if not arrived_only:
        ready += source_status.material_ready(status or {}, today_d)
    if allowed is not None:
        ready = [a for a in ready
                 if (status.get(a) or {}).get("material_pool") != "sourced-backlog" or allowed(a)]
    if not ready:
        return origins
    by_asin = {o["asin"]: o for o in origins}
    front = []
    same_product = None
    if any(a not in by_asin and a not in busy for a in ready):
        same_product = checker()
        claim = getattr(same_product, "claim", None)
        if claim is not None:
            for o in origins:
                claim(o["asin"])
    for asin in ready:
        if asin in by_asin:
            front.append(by_asin.pop(asin))
        elif asin not in busy and os.path.exists(os.path.join(per_dir, asin, "amazon.json")):
            # 商品データの無い商品はプロンプトが組めない (build_jules_prompt が SystemExit)
            if same_product is not None:
                try:
                    if same_product(asin):
                        continue
                    claim = getattr(same_product, "claim", None)
                    if claim is not None:
                        claim(asin)
                except Exception:  # noqa: BLE001,S112 — 判定の失敗で止めない (fail-open)
                    pass
            e = status.get(asin) or {}
            front.append({"asin": asin, "pool": e.get("material_pool") or "",
                          "source_keyword": e.get("material_source_keyword")})
    return front + [o for o in origins if o["asin"] in by_asin]


def process(env, ledger, locks, args, state_dir, run_dir, origin, today, stats, prs, status=None,
            check_due=True, searcher=None):
    """候補 1 件を書いて検査し、合格なら PR。戻り値 "stop" ならその回をやめる。

    status (source_status の dict) を渡すと、今は見直さない商品は開かずに飛ばし、事前チェックの
    結果を記録する (候補供給 P1b)。check_due=False (--asin で指定した商品) は飛ばさない。
    """
    import build_jules_prompt as bjp
    asin = origin["asin"]
    today_d = dt.date.fromisoformat(today)
    has_material = has_writer_material(asin, today=today)
    if (status is not None and check_due and not has_material
            and source_status.material_waiting(status.get(asin), today_d)
            and not ahead_wait_over(status.get(asin), asin, origin, today_d)):
        # #4841 B: 体験談素材を待っている。素材が先に届けば待ちの途中でも書く
        stats["skip_material_wait"] = stats.get("skip_material_wait", 0) + 1
        ledger.add("skip_material_wait", asin=asin,
                   until=(status.get(asin) or {}).get("material_wait_until"))
        return ""
    cand = bjp.source_candidates(asin, no_web=True)
    if status is not None and check_due:
        ok, why = source_status.due(status.get(asin), known_targets(cand), today_d)
        if not ok:
            stats["skip_status"] = stats.get("skip_status", 0) + 1
            ledger.add("skip_status", asin=asin, state=why)
            return ""
    stats["prechecked"] += 1
    page_blocks = {}  # 開いたページの段落。書き手に渡す本文の抜き出しに使う
    need = required_non_sales_sites(asin)
    cand, excerpts, citable, sites = extra_search(
        env, ledger, searcher, asin,
        usable_sources(env, asin, precheck(asin, env.fetch, cand, page_blocks=page_blocks), need), need, stats,
        new_product=need < 2, page_blocks=page_blocks)
    if status is not None:
        source_status.record(status, asin, sites=len(sites), need=need,
                             checked_urls=checked_urls(cand, excerpts),
                             today=today_d, new_product=need < 2,
                             has_article=origin.get("pool") == "rewrite-queue",
                             # 初観測は新発売の見直し日にだけ要る。git log は 1 回だけ計算して状態に持つ
                             first=source_status.first_seen(asin, cached=status.get(asin),
                                                            use_git=need < 2))
    if len(sites) < need:
        stats["skip_sources"] += 1
        ledger.add("skip_sources", asin=asin, sites=len(sites), n_citable=len(citable),
                   n_candidates=len(excerpts), pool=origin.get("pool") or "")
        return ""
    if asin in env.spent:
        # 数に入れない出典もプロンプトには出るので、書き手が使ったときに検査で落とさない
        citable = bjp.citable_urls(cand, excerpts)
    wait_days = getattr(args, "material_wait_days", 0)
    entry = status.get(asin) if status is not None else None
    if (isinstance(entry, dict) and check_due and not args.dry_run and not has_material
            and wait_days > 0 and (need >= 2 or origin.get("pool") in MATERIAL_WAIT_POOLS)
            and not entry.get("material_requested")
            and stats.get("material_requested", 0) < getattr(args, "material_wait_max", 0)
            and stats.get("material_requested", 0) < stats["prs"]):
        # #4841 B: 出典は届いたが体験談素材が無い。1 回だけ見送り、マイニングに先に掘らせる
        # (新発売 = need < 2 は早く書く方が効くので、在庫から選んだもの以外は待たせない)。見送るのはその回に書いた本数
        # 未満まで (書く・見送るを交互に)。出典を通る商品が少ない日に全部を見送って、記事 PR が
        # 48 時間出ない (63 の見張りが赤くなる) のを避ける
        source_status.request_material(entry, today_d, wait_days, origin.get("pool") or "",
                                       origin.get("source_keyword"))
        stats["material_requested"] = stats.get("material_requested", 0) + 1
        ledger.add("material_wait", asin=asin, until=entry["material_wait_until"],
                   pool=origin.get("pool") or "")
        return ""
    if not args.dry_run and not locks.acquire(asin):
        stats["lock_busy"] += 1
        ledger.add("lock_busy", asin=asin)
        return ""
    if isinstance(entry, dict) and entry.get("material_requested"):
        # 待ちは 1 回だけ。書きに行ったら印を外す (書き損じても翌日また先頭に戻らない・
        # マイニングにも頼み続けない)
        for k in source_status.MATERIAL_KEYS:
            entry.pop(k, None)
    # navi-brain#287: 商品写真を書き手に直接見せる (ollama の予備は写真なし)
    photos = (env.photos(asin, Path(state_dir) / "ws" / "photos", args.max_photos)
              if args.backend == "agy" and args.max_photos > 0 else [])
    prompt = bjp.build_prompt(asin, today=today, no_web=True, excerpts=excerpts, page_blocks=page_blocks,
                              photos=len(photos))
    # #4841 A: プロンプトに体験談素材を入れたかを記録する (情報量監査の群分けに使う)
    exp_in_prompt = EXPERIENCE_MARK in prompt
    exp_generated_at = experience_info(asin)[1] if exp_in_prompt else None
    # navi-brain#185 U3: Muse の購入者の声を渡したか (渡した記事の本数を数える)
    voices_in_prompt = bjp.VOICES_MARK in prompt
    adir = run_dir / asin
    save(adir, "prompt.txt", prompt)
    allowed = urls_in_text(prompt)
    previous = feedback = None
    fails = []
    first_fails = []
    last_article = {}
    for attempt in (1, 2):
        stats["calls"] += 1
        wr = write_once(env, ledger, prompt, asin, attempt, args, state_dir, previous, feedback, photos)
        stats["tokens"] += tokens_of(wr.usage)
        stats["secs"] += wr.secs
        save(adir, f"response-{attempt}.txt", wr.text or "")
        if wr.error == "quota":
            until = mark_quota(state_dir, env.now(), wr.reset_s)
            locks.release(asin)
            stats["quota_stop"] = True
            ledger.add("quota", asin=asin, reset_s=wr.reset_s,
                       until=iso(dt.datetime.fromtimestamp(until, dt.timezone.utc)))
            return "stop"
        if wr.error in ("empty", "parse") and attempt == 2 and first_fails:
            # navi-brain#170 R4: 1 回目は記事として読めたのに、書き直しで JSON を出さなかった
            # = 書き手が「この材料では直せない」と断った。parse と記録すると #171 の表で
            # 書式の崩れに見えるので、1 回目の理由 (本当の原因) と refused を残す
            fails = first_fails + [("refused", "書き直しで記事 JSON を出さなかった (書き手の断り): "
                                    + " ".join((wr.text or "").split())[:300])]
        elif wr.error in ("empty", "parse"):
            fails = [(wr.error, "記事 JSON として読めなかった。```json のコードブロック 1 個だけを出す")]
        elif wr.error:
            locks.release(asin)
            stats["errors"] += 1
            ledger.add("error", asin=asin, stage="write", error=wr.error,
                       detail=(wr.error_text or "")[-500:])
            return "stop" if wr.error == "auth" else ""
        else:
            last_article = wr.article
            fails, score = check_article(env, wr, asin, today, allowed, citable)
            if not fails:
                stats["passed"] += 1
                rewrites = attempt - 1
                save(adir, "article.json", json.dumps(wr.article, ensure_ascii=False, indent=2))
                if args.dry_run:
                    ledger.add("pass", asin=asin, dry_run=True, score=score, attempts=attempt)
                    return ""
                meta = {"backend": args.backend, "model": wr.model, "score": score, "rewrites": rewrites}
                try:
                    url, branch = create_pr(env, asin, today, wr.article, meta, state_dir)
                except Exception as e:  # noqa: BLE001
                    locks.release(asin)
                    stats["errors"] += 1
                    ledger.add("error", asin=asin, stage="pr", error="pr", detail=str(e)[:500])
                    return ""
                locks.keep(asin)
                if status is not None:
                    # 記事ができた。行を消すとリポジトリの写しとの合わせで前の状態が戻るので、印を残す
                    status[asin] = {"state": "written", "checked_at": today}
                stats["prs"] += 1
                prs.append({"asin": asin, "pool": origin.get("pool") or "",
                            "source_keyword": origin.get("source_keyword"),
                            "cluster": origin.get("cluster"),
                            "experience_in_prompt": exp_in_prompt,
                            "experience_generated_at": exp_generated_at,
                            "voices_in_prompt": voices_in_prompt})
                ledger.add("pr", asin=asin, url=url, branch=branch, score=score, attempts=attempt,
                           pool=origin.get("pool") or "", source_keyword=origin.get("source_keyword"),
                           experience_in_prompt=exp_in_prompt,
                           experience_generated_at=exp_generated_at,
                           voices_in_prompt=voices_in_prompt)
                return ""
        if attempt == 1:
            # 1 回目の不合格の理由 (記事として読めたときだけ。読めなかったときは断りと区別できない)
            first_fails = [] if wr.error else list(fails)
            previous = wr.text or ""
            feedback = feedback_text(fails)
            save(adir, "feedback.txt", feedback)
    locks.release(asin)
    stats["failed"] += 1
    details = feedback_text(fails)
    save(adir, "failed.txt", details)
    cited = {normalize_url(s["url"]) for s in last_article.get("sources") or []
             if isinstance(s, dict) and isinstance(s.get("url"), str)}
    ledger.add("failed", asin=asin, reasons=sorted({n for n, _ in fails}), details=details[:1500],
               offered=sorted(citable), cited=[u for u in sorted(citable) if normalize_url(u) in cited])
    if check_due:
        env.spent = spent_sources(read_ledger(state_dir), state_dir)
    if status is not None and asin in env.spent:
        # 出典でまた落ちた。状態を「足りない」に直し、新しい出典の候補が出るか、別の検索
        # (backfill_sources) で届くまで候補に戻さない
        good = usable_sources(env, asin, (cand, excerpts, citable, sites), need)
        source_status.record(status, asin, sites=len(good[3]), need=need, checked_urls=checked_urls(cand, excerpts),
                             today=today_d, new_product=need < 2,
                             has_article=origin.get("pool") == "rewrite-queue",
                             first=source_status.first_seen(asin, cached=status.get(asin), use_git=need < 2))
    return ""


def pull_private_analytics(env, ledger):
    """GSC の表示回数 (書き直しの選定が読む gsc_by_page.jsonl) などを private の置き場から取り込む。

    public の amazon には置かない (scripts/private_analytics.py)。K8 では gh の認証を使う。
    取れなくても記事は書く (選定が表示回数抜きになるだけ) が、黙らずに記録と警告を残す。
    """
    script = str(Path(__file__).resolve().parent / "private_analytics.py")
    try:
        r = env.run([env.python, script, "pull"], timeout=300)
    except (subprocess.TimeoutExpired, OSError) as e:
        r = subprocess.CompletedProcess([], 1, "", f"{type(e).__name__}: {e}")
    if r.returncode == 0:
        ledger.add("private_analytics", ok=True)
        return True
    msg = (r.stderr or r.stdout or "").strip()[-300:]
    ledger.add("private_analytics", ok=False, error=msg)
    print(f"WARN private analytics を取り込めなかった。書き直しの選定は表示回数抜きになる: {msg}",
          file=sys.stderr)
    return False


def arrived_tried(rows, today):
    """素材が届いた商品のうち、素材を頼んだ後に今日もう試した ASIN。"""
    out = set()
    for r in rows:
        if r.get("jst_date") != today or not r.get("asin"):
            continue
        if r.get("event") == "material_wait":
            out.discard(r["asin"])
        elif r.get("event") in ARRIVED_TRIED:
            out.add(r["asin"])
    return out


def due_kind(rows, status, now, max_articles, max_calls, max_tokens=MAX_TOKENS):
    """今の時刻に記事レーンがすること。DUE_* のどれかと、画面に出す理由を返す (AI も通信も使わない)。

    全部の回は、直近の予定時刻 (FULL_SLOTS) の後にまだ始めていなければ始める (K8 が止まっていて
    予定を逃したときも、起きた後に 1 回だけ走る)。それ以外は、素材が届いて書ける商品があるときだけ起きる。
    """
    local = now.astimezone(JST)
    slots = [local.replace(hour=h, minute=m, second=0, microsecond=0) - dt.timedelta(days=d)
             for d in (0, 1) for h, m in FULL_SLOTS]
    slot = max(s for s in slots if s <= local)
    ran = any(r.get("event") == "run_start" and not r.get("dry_run")
              and not r.get("arrived_only") and not r.get("forced")
              and (t := parse_ts(r.get("ts"))) and t >= slot for r in rows)
    if not ran:
        last = (slot.hour, slot.minute) == FULL_SLOTS[-1]
        return (DUE_FULL if last else DUE_FULL_HOLD), f"full {slot:%H:%M}"
    today = jst_day(now)
    calls, tokens, done = day_usage(rows, today, False)
    if done >= max_articles or calls >= max_calls or tokens >= max_tokens:
        return DUE_NOTHING, "daily cap"
    tried = arrived_tried(rows, today)
    arrived = [a for a in material_arrived(status, dt.date.fromisoformat(today)) if a not in tried]
    return (DUE_ARRIVED, "arrived " + " ".join(arrived)) if arrived else (DUE_NOTHING, "nothing arrived")


def cmd_due(args, env):
    state = Path(args.state_dir)
    now = env.now()
    status = source_status.merge(source_status.load(source_status.REPO_PATH),
                                 source_status.load(state / source_status.FILE_NAME))
    code, why = due_kind(read_ledger(state), status, now, args.max_articles, args.max_calls,
                         args.max_tokens)
    if code == DUE_ARRIVED and quota_gate(state, args.model, now):
        code, why = DUE_NOTHING, "quota"
    print(why)
    return code


def cmd_run(args, env):
    state = Path(args.state_dir)
    state.mkdir(parents=True, exist_ok=True)
    now = env.now()
    run_id = args.run_id or now.astimezone(JST).strftime("%Y%m%d-%H%M%S")
    ledger = Ledger(state, run_id, env)
    today = jst_day(now)
    stats = {"candidates": 0, "prechecked": 0, "skip_sources": 0, "lock_busy": 0, "calls": 0,
             "tokens": 0, "secs": 0.0, "passed": 0, "prs": 0, "failed": 0, "errors": 0,
             "quota_stop": False, "gate": ""}
    ledger.add("run_start", dry_run=args.dry_run, backend=args.backend, model=args.model,
               max_articles=args.max_articles, arrived_only=args.arrived_only, forced=bool(args.asin))
    if not args.arrived_only:  # 書き直しの選定が読むもの。届いた商品だけを書く回は選ばない
        pull_private_analytics(env, ledger)
    locks = LockSession(env)
    prs = []
    current = None  # 今見ている商品。落ちたときに記録し、同じ商品で起き続けないようにする
    code = 0
    status_path = state / source_status.FILE_NAME
    status = None
    import extra_source_search
    # プロンプトを組む側 (build_jules_prompt) も、別の検索で見つけた URL をここから読む
    os.environ[extra_source_search.SOURCES_ENV] = str(state / extra_source_search.SOURCES_NAME)
    searcher = None if args.dry_run else extra_source_search.searcher_from_env(
        state, args.max_extra_searches, now.astimezone(JST))
    try:
        if (args.max_listings > 0 and not args.dry_run and not args.asin and not args.arrived_only and args.backend == "agy"
                and not quota_gate(state, args.model, now)
                and not quota_gate(state, args.listing_model or LISTING_MODEL_FALLBACK, now)):
            try:
                _, res = review_listings(env, ledger, args, run_id, state)
                # 枠切れなら記事も書かない (quota_until.json が下の関門で止める)。終了コードも枠切れにする
                stats["quota_stop"] = res.get("error") == "quota"
            except Exception as e:  # noqa: BLE001 — 見比べが落ちても記事は書く (価格は出ないまま)
                ledger.add("error", stage="listing_review", error=type(e).__name__, detail=str(e)[:500])
        rows = read_ledger(state)
        # 人が --asin で指定した商品は、繰り返し落ちていても書かせる
        env.spent = {} if args.asin else spent_sources(rows, state)
        # 出典の状態 (候補供給 P1b)。K8 の写しが正。無ければリポジトリの写しから始める
        status = source_status.merge(source_status.load(source_status.REPO_PATH),
                                     source_status.load(status_path))
        gate = quota_gate(state, args.model, now) if args.backend == "agy" else ""
        calls, tokens, done = day_usage(rows, today, args.dry_run)
        if not gate and calls >= args.max_calls:
            gate = f"daily calls {calls} >= {args.max_calls}"
        if not gate and tokens >= args.max_tokens:
            gate = f"daily tokens {tokens} >= {args.max_tokens}"
        if not gate and done >= args.max_articles:
            gate = f"daily articles {done} >= {args.max_articles}"
        if gate:
            stats["gate"] = gate
            ledger.add("gate", reason=gate)
        else:
            run_dir = state / "runs" / run_id
            today_d = dt.date.fromisoformat(today)
            skip = set() if args.asin else not_due_asins(status, today_d)
            import lane_intent
            intent = lane_intent.update(state, today_d, save=not args.dry_run)
            clusters = {} if args.asin else open_cluster_asins(env)
            arrived = [] if args.asin else material_arrived(status, today_d)
            if args.arrived_only:
                tried = arrived_tried(rows, today)
                arrived = [a for a in arrived if a not in tried]
                origins = []
                if arrived:
                    write_closed_rows(env, rows, state)  # 閉じた PR の一覧は pick が書く。選ばない回はここで書く
            else:
                spares = REWRITE_SPARES if args.max_rewrites > 0 else 0
                origins = pick(env, rows, state, run_id, args.asin, args.max_rewrites + spares, exclude=skip)
                if not args.asin:
                    import article_pick
                    if article_pick.LAST_DROPS:
                        # 候補に入ったのに外れた商品と理由 (navi-brain#301)。報告の表が選び方ごとに数える
                        ledger.add("pick_drops", drops=[dict(d) for d in article_pick.LAST_DROPS])
            if not args.asin and not args.arrived_only and args.max_backlog > 0:
                # D1: 出典が揃った未記事の商品を候補の後ろに足す (通常の候補を見終わってから見る)
                # 事前チェックの上限は通常の候補・書き直し (2 段目)・記事の点検の分を残して使う
                # 書き直しの予備は数えない (枠が埋まれば開かない。開いた分は room が上限で止める)
                spare = max(0, sum(o.get("pool") == "rewrite-queue" for o in origins) - args.max_rewrites)
                cap = min(args.max_backlog, args.max_prechecks - (len(origins) - spare) - args.max_rewrites
                          - ARTICLE_RECHECKS)
                try:
                    more = backlog_origins(env, rows, origins, skip, cap, status,
                                           closed_path=state / "closed_article_prs.json", intent=intent)
                except Exception as e:  # noqa: BLE001 — 足す候補が組めなくても通常の候補は書く
                    more = []
                    ledger.add("error", stage="backlog", error=type(e).__name__, detail=str(e)[:500])
                stats["backlog"] = len(more)
                origins = origins + more
            if not args.asin:
                # #4841 B: 体験談素材の待ちが明けた商品を先頭に戻す (見送った分を取りこぼさない)。
                # 新しく見送るのをやめた回 (--material-wait-days 0) でも、待っていた分は戻す
                try:
                    import article_pick
                    busy = (article_asins() | open_pr_asins(env) | locked_asins(env) | skip
                            | recent_skips(rows, env.now())
                            | article_pick.load_blocklist() | article_pick.load_quarantine())
                    busy = article_pick.exclude_recently_failed(
                        busy, path=str(state / "closed_article_prs.json"))
                    origins = material_origins(status, today_d, origins, busy, arrived=arrived,
                                               arrived_only=args.arrived_only,
                                               allowed=lambda a: worth_effort(a, a in clusters))
                    for a in sorted(set(arrived) - {o["asin"] for o in origins}):
                        # 記事ができていた・同じ商品の別の色ができた等で書かない。印が無いと due が起き続ける。
                        # gh が落ちて判定できなかったときは印を付けない (次の回でやり直す)
                        ledger.add("arrived_skip", asin=a)
                except Exception as e:  # noqa: BLE001 — 戻せなくても通常の候補は書く
                    ledger.add("error", stage="material", error=type(e).__name__, detail=str(e)[:500])
            stats["candidates"] = len(origins)
            seen = set()

            def held():
                """素材が届いた商品のために空けておく枠 (navi-brain#287)。"""
                if not args.hold_for_material or args.dry_run:
                    return 0
                return min(args.hold_for_material, material_held(status, today_d))

            def room(hold=True):
                if (done + stats["prs" if not args.dry_run else "passed"] + (held() if hold else 0)
                        >= args.max_articles):
                    return False
                if calls + stats["calls"] >= args.max_calls or tokens + stats["tokens"] >= args.max_tokens:
                    ledger.add("gate", reason="daily cap reached during run")
                    return False
                if stats["prechecked"] >= args.max_prechecks:
                    return False
                if jst_day(env.now()) != today:
                    # 日をまたいだら止める (slug の日付と 1 日の上限の数え方がずれる)。続きは次の回
                    ledger.add("gate", reason="JST date changed during run")
                    return False
                return True

            stopped = False
            rewrites_left = args.max_rewrites
            rewrites_seen = 0
            for origin in origins:
                # 書き直しは、書き手を呼んだ商品だけを枠に数える (出典不足なら次の商品を見る)。
                # 素材が届いた商品も枠に数えるが、枠が埋まっていても書く
                is_rewrite = args.max_rewrites > 0 and origin.get("pool") == "rewrite-queue"
                if is_rewrite and rewrites_left <= 0 and origin["asin"] not in arrived:
                    continue
                rewrites_seen += is_rewrite
                if not room(hold=origin["asin"] not in arrived):  # 届いた商品は先頭にあり、空けた枠を使う
                    break
                current = origin["asin"]
                seen.add(origin["asin"])
                calls_before = stats["calls"]
                if process(env, ledger, locks, args, state, run_dir, origin, today, stats, prs,
                           status=status, check_due=not args.asin,
                           # 別の検索は回数に限りがある。予備の分まで引くと新記事と在庫の分が残らない
                           searcher=None if (is_rewrite and rewrites_seen > args.max_rewrites)
                           or not (is_rewrite or args.asin or origin.get("pool") == "first-party"
                                   or worth_effort(origin["asin"], origin["asin"] in clusters))
                           else searcher) == "stop":
                    stopped = True
                    break
                if is_rewrite and stats["calls"] > calls_before:
                    rewrites_left -= 1
            # 2 段目 (候補供給 P1b, §4.7 M4): 新規の候補を見終わって本数に届かなければ、
            # 同じ回の残りの枠で書き直し待ちから拾う
            left = args.max_articles - done - stats["prs" if not args.dry_run else "passed"] - held()
            if not stopped and not args.asin and not args.arrived_only and args.max_rewrites > 0 and left > 0 and room():
                more = [o for o in pick(env, rows, state, run_id, None, left + REWRITE_SPARES, exclude=skip | seen)
                        if o.get("pool") == "rewrite-queue" and o["asin"] not in seen]
                stats["second_stage"] = 0  # 見た商品の数
                for origin in more:
                    if left <= 0 or not room():
                        break
                    stats["second_stage"] += 1
                    calls_before = stats["calls"]
                    current = origin["asin"]
                    seen.add(origin["asin"])
                    if process(env, ledger, locks, args, state, run_dir, origin, today, stats, prs,
                               status=status, searcher=searcher if stats["second_stage"] <= args.max_rewrites
                               else None) == "stop":
                        stopped = True
                        break
                    left -= stats["calls"] > calls_before  # 落ちた分も数え、書き手を呼び続けない
            current = None
            if not stopped and not args.asin and not args.arrived_only:
                recheck_articles(env, ledger, args, status, today, stats)
                try:
                    backfill_sources(env, ledger, searcher, status, today, stats, intent=intent)
                except Exception as e:  # noqa: BLE001 — 探し直しが落ちても、書いた記事の後始末はする
                    ledger.add("error", stage="backfill", error=type(e).__name__)
                if args.stock_ahead > 0 and not args.dry_run:
                    try:
                        stock_ahead(env, ledger, args, rows, status, skip, today, stats,
                                    closed_path=state / "closed_article_prs.json", seen=seen, intent=intent)
                    except Exception as e:  # noqa: BLE001 — 先回りが落ちても、書いた記事の後始末はする
                        ledger.add("error", stage="stock_ahead", error=type(e).__name__)
            if searcher is not None and searcher.off:
                ledger.add("extra_search_off", engines=searcher.off)
            if prs and not args.dry_run:
                try:
                    url = record_origin(env, prs, run_id, state)
                    if url:
                        ledger.add("origin", url=url)
                except Exception as e:  # noqa: BLE001 — 台帳の PR が出なくても記事は出ている
                    ledger.add("error", stage="origin", error="origin", detail=str(e)[:500])
            if not args.dry_run:
                source_status.save(status_path, status)
                try:
                    url = publish_status(env, run_id, state, status)
                    if url:
                        ledger.add("status_pr", url=url)
                except Exception as e:  # noqa: BLE001 — 状態の PR が出なくても K8 の写しは残る
                    ledger.add("error", stage="status", error="status", detail=str(e)[:500])
        if stats["quota_stop"]:
            code = 3
    except Exception as e:  # noqa: BLE001
        code = 1
        stats["errors"] += 1
        ledger.add("error", stage="crash", asin=current, error=type(e).__name__,
                   detail=traceback.format_exc()[-1500:])
    finally:
        locks.release_all()
        if status is not None and not args.dry_run:
            try:
                source_status.save(status_path, status)  # 途中で落ちても調べた結果は残す
            except OSError:
                pass
    stats["secs"] = round(stats["secs"], 1)
    ledger.add("run_end", **stats)
    print(json.dumps(dict(stats, run_id=run_id), ensure_ascii=False))
    return code


# ---------------------------------------------------------------- report

def _runs(rows):
    runs = {}
    for r in rows:
        runs.setdefault(r.get("run_id"), []).append(r)
    return runs


# navi-brain#170 §7-2 (K 2026-12-03): agy の枠は「記事を優先」と先に決めず、毎週この数字で
# 記事の上限を上げ下げする
RULE_QUOTA_DAYS = 2   # 枠切れの日が週にこれ以上 → 上限を下げる
RULE_CAP_DAYS = 3     # 枠切れ 0 かつ 上限に届いた日が週にこれ以上 → 上限を上げる


def mcp_quota_days(path=None):
    """agy MCP (Claude 側の依頼) が Gemini の枠切れで失敗した日 (JST の日付) の集合。読めなければ空。"""
    if path is None:
        path = Path(os.environ.get("LOCALAPPDATA", "")) / "agy" / "usage.jsonl"
    out = set()
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(r, dict):
                    continue
                err = str(r.get("error") or "").lower()
                # 記事の書き手と同じ Gemini の枠だけを数える。agy の中の Claude・Codex・opencode の枠切れは
                # 書き手の枠を使わないので数えない (2026-12-13 に agy の Claude の枠切れが 5 件あった)
                model = str(r.get("model") or "")
                if model and not model.startswith("gemini"):
                    continue
                # 重いモデルの枠切れで軽いモデルにやり直して通ったものは数えない (ok が真)
                if not r.get("ok") and ("quota" in err or "resource_exhausted" in err or "429" in err):
                    out.add(str(r.get("ts") or "")[:10])  # ts は K8 の現地時刻 (JST)
    except OSError:
        return set()
    return out


def weekly_rule(rows, now, days=7, other_quota_days=()):
    """週の基準 (navi-brain#170 §7-2) の 1 行。(枠切れの日, 上限に届いた日, 判定) を返す。"""
    window = {jst_day(now - dt.timedelta(days=i)) for i in range(days)}
    # 試運転の回は数えない。日をまたいだ枠切れの待ち (lane quota wait) は、その日も実際に
    # 書けなかったので枠切れの日に数える
    dry = {r.get("run_id") for r in rows if r.get("event") == "run_start" and r.get("dry_run")}
    rows = [r for r in rows if r.get("run_id") not in dry or r.get("run_id") is None]
    quota = {r.get("jst_date") for r in rows
             if r.get("event") == "quota"
             or (r.get("event") == "gate" and "quota" in str(r.get("reason") or ""))}
    quota = (quota | set(other_quota_days)) & window
    cap = set()
    for day in window:
        drows = [r for r in rows if r.get("jst_date") == day]
        limits = [int(r.get("max_articles") or 0) for r in drows if r.get("event") == "run_start"]
        prs = sum(1 for r in drows if r.get("event") == "pr")
        if (limits and prs >= max(limits) > 0) or any(
                r.get("event") == "gate" and str(r.get("reason") or "").startswith("daily articles")
                for r in drows):
            cap.add(day)
    if len(quota) >= RULE_QUOTA_DAYS:
        verdict = "記事の上限を下げる（Claude 側の agy の依頼も減らす）"
    elif not quota and len(cap) >= RULE_CAP_DAYS:
        verdict = "記事の上限を上げる"
    else:
        verdict = "据え置き"
    return len(quota), len(cap), verdict


FUNNEL_DAYS = 14
FUNNEL_POOLS = {"ranking-sniper": "売れ筋", "demand": "需要", "cluster": "まとめの予定",
                "sourced-backlog": "在庫", "supply-random": "ランダム", "first-party": "本家"}
DROP_LABELS = {"deferred": "収集待ち", "same_product": "同じ商品", "genre": "ジャンル違い", "blocklist": "除外済み"}


def funnel_lines(rows, now, days=FUNNEL_DAYS):
    """選び方 × 新しさごとに、候補に入った商品がどこで減ったか (navi-brain#301)。商品は 1 回だけ数える。

    同じ商品が何度も出るので、記事 > 出典不足 > 選ぶ段階で外れた、の順で 1 つに決める。
    選び方の記録が無い行 (2026-12-30 より前の出典不足) は数えない。
    """
    window = {jst_day(now - dt.timedelta(days=i)) for i in range(days)}
    last = {}
    for r in rows:
        if r.get("jst_date") not in window:
            continue
        if r.get("event") == "pick_drops":
            for d in r.get("drops") or []:
                if d.get("pool") and last.get(d["asin"], ("", "", 0))[2] <= 1:
                    last[d["asin"]] = (d["pool"], DROP_LABELS.get(d.get("reason"), "ほか"), 1)
        elif r.get("event") in ("skip_sources", "pr") and r.get("pool") and r.get("pool") != "rewrite-queue":
            rank = 3 if r["event"] == "pr" else 2
            if last.get(r["asin"], ("", "", 0))[2] <= rank:
                last[r["asin"]] = (r["pool"], "記事" if rank == 3 else "出典不足", rank)
    if not any(v[2] == 1 for v in last.values()):
        return []
    cols = ["記事", "出典不足", *DROP_LABELS.values()]
    table = {}
    for asin, (pool, what, _) in last.items():
        c = table.setdefault((pool, is_new_product(asin)), dict.fromkeys(cols, 0))
        c[what] = c.get(what, 0) + 1
    order = list(FUNNEL_POOLS)
    out = ["", f"選び方ごとの行き先（直近 {days} 日・商品の数）:", "",
           "| 選び方 | 商品 | 計 | " + " | ".join(cols) + " |", "|---|---|" + "--:|" * (len(cols) + 1)]
    for (pool, new), c in sorted(table.items(), key=lambda x: (
            order.index(x[0][0]) if x[0][0] in order else 99, not x[0][1])):
        out.append(f"| {FUNNEL_POOLS.get(pool, pool)} | {'新しい' if new else '古い'} | {sum(c.values())} | "
                   + " | ".join(str(c[k]) for k in cols) + " |")
    return out


def build_report(rows, pr_states, now, days=7, other_quota_days=()):
    """台帳から直近の集計を Markdown (日本語) にする。pr_states は {url: state} か None。

    other_quota_days: 記事レーン以外 (agy MCP) が枠切れで失敗した日。週の基準に足す。
    """
    runs = _runs(rows)
    ends = [r for r in rows if r.get("event") == "run_end"]
    if not ends:
        return "## 記事レーン（k8-writer）\n\n台帳にまだ回の記録が無い。\n"
    last_end = ends[-1]
    last_id = last_end.get("run_id")
    last_rows = runs.get(last_id, [])
    last_ts = parse_ts(last_end.get("ts")) or now
    warns = []
    if any(r.get("event") == "error" and r.get("stage") == "crash" for r in last_rows):
        warns.append("最新の回が例外で落ちた")
    if any(r.get("event") == "error" and r.get("error") == "auth" for r in last_rows):
        warns.append("agy の認証切れ (K8 で agy を起動して再ログインが要る)")
    if last_end.get("quota_stop"):
        warns.append("最新の回が agy の枠切れで止まった")
    real_days = sorted({r.get("jst_date") for r in rows
                        if r.get("event") == "run_start" and not r.get("dry_run")})
    today = jst_day(now)
    yesterday = jst_day(now - dt.timedelta(days=1))
    if real_days and real_days[0] <= jst_day(now - dt.timedelta(days=2)):
        recent_prs = [r for r in rows if r.get("event") == "pr" and r.get("jst_date") in (today, yesterday)]
        if not recent_prs:
            warns.append("直近 2 日 (今日と昨日) の記事 PR が 0 本")
    head = f"## {'⚠ ' if warns else ''}記事レーン（k8-writer）{last_ts.astimezone(JST).strftime('%Y-%m-%d %H:%M')} の回"
    lines = [head, ""]
    if warns:
        lines += ["**" + "・".join(warns) + "**", ""]
    start = next((r for r in last_rows if r.get("event") == "run_start"), {})
    fails = [r for r in last_rows if r.get("event") == "failed"]
    reason_count = {}
    for r in fails:
        for n in r.get("reasons") or []:
            reason_count[n] = reason_count.get(n, 0) + 1
    gate = last_end.get("gate")
    lines += [
        f"- 種類: {'試運転 (PR を作らない)' if start.get('dry_run') else '本番'}・書き手 {start.get('backend')} / {start.get('model')}",
        f"- 候補 {last_end.get('candidates', 0)}（うち出典つき未記事 {last_end.get('backlog', 0)}・"
        f"PR {sum(1 for r in last_rows if r.get('event') == 'pr' and r.get('pool') == 'sourced-backlog')}）・"
        f"出典を確かめた {last_end.get('prechecked', 0)}・"
        f"出典不足で外した {last_end.get('skip_sources', 0)}・ロック中で飛ばした {last_end.get('lock_busy', 0)}",
        f"- 書き手の呼び出し {last_end.get('calls', 0)} 回・合格 {last_end.get('passed', 0)}・PR {last_end.get('prs', 0)}・"
        f"不合格 {last_end.get('failed', 0)}・エラー {last_end.get('errors', 0)}・枠切れ {'あり' if last_end.get('quota_stop') else 'なし'}",
        f"- 所要 {round((last_end.get('secs') or 0) / 60, 1)} 分（書き手の時間の合計）・トークン {round((last_end.get('tokens') or 0) / 10000, 1)} 万",
    ]
    if last_end.get("extra_searched"):
        off = next((r.get("engines") for r in last_rows if r.get("event") == "extra_search_off"), None)
        lines.append(f"- 出典の探し直し（別の検索）: {last_end['extra_searched']} 商品・"
                     f"届いた {last_end.get('extra_ok', 0)}"
                     + ("・使えなかった検索: " + "、".join(f"{k} ({v})" for k, v in off.items()) if off else ""))
    if gate:
        lines.append(f"- 書かずに終えた理由: {gate}")
    seen = next((r for r in reversed(rows) if r.get("event") == "listing_review" and r.get("pending")), None)
    if seen:
        lines.append(f"- 楽天・Yahoo の出品の見比べ（{seen.get('jst_date')}）: 同じ {seen.get('same', 0)}・"
                     f"別の商品 {seen.get('other', 0)}・決められない {seen.get('unsure', 0)}・"
                     f"残り {seen.get('left', 0)}"
                     f"（Decision で決めた {seen.get('decided_by_decision', 0)}・agy に聞いた {seen.get('asked', 0)}・"
                     f"トークン {round((seen.get('tokens') or 0) / 10000, 1)} 万）"
                     + (f"・途中で止まった ({seen['error']})" if seen.get("error") else "")
                     + (f"・Decision 停止 ({seen['decision_error']})" if seen.get("decision_error") else ""))
    if reason_count:
        lines.append("- 不合格の理由: " + "、".join(f"{k} {v}" for k, v in sorted(reason_count.items(), key=lambda x: -x[1])))
    problems = [r for r in last_rows if r.get("event") in ("failed", "error")][:10]
    if problems:
        lines += ["", "不合格・エラーの記事:"]
        for r in problems:
            what = ", ".join(r.get("reasons") or []) if r.get("event") == "failed" else f"{r.get('stage')}: {r.get('error')}"
            lines.append(f"- {r.get('asin') or '-'}: {what}")
    lines += ["", f"直近 {days} 日:", "",
              "| 日付 | 回 | 書いた | 合格 | PR | マージ | 閉じた | 出典不足 | 不合格の主な理由 | 枠切れ | 1 本の平均所要(分) | トークン(万) |",
              "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for i in range(days - 1, -1, -1):
        day = jst_day(now - dt.timedelta(days=i))
        drows = [r for r in rows if r.get("jst_date") == day]
        if not drows:
            lines.append(f"| {day} | 0 | - | - | - | - | - | - | - | - | - | - |")
            continue
        n_runs = sum(1 for r in drows if r.get("event") == "run_start")
        writes = [r for r in drows if r.get("event") == "write"]
        passed = sum(1 for r in drows if r.get("event") == "pass") + sum(1 for r in drows if r.get("event") == "pr")
        prs = [r for r in drows if r.get("event") == "pr"]
        if pr_states is None:
            merged = closed = "?"
        else:
            merged = sum(1 for r in prs if pr_states.get(r.get("url")) == "MERGED")
            closed = sum(1 for r in prs if pr_states.get(r.get("url")) == "CLOSED")
        skips = sum(1 for r in drows if r.get("event") == "skip_sources")
        rc = {}
        for r in drows:
            if r.get("event") == "failed":
                for n in r.get("reasons") or []:
                    rc[n] = rc.get(n, 0) + 1
        top = "、".join(k for k, _ in sorted(rc.items(), key=lambda x: -x[1])[:2]) or "-"
        quota = sum(1 for r in drows if r.get("event") == "quota")
        articles = {r.get("asin") for r in writes}
        secs = sum(float(r.get("secs") or 0) for r in writes)
        avg = round(secs / 60 / len(articles), 1) if articles else "-"
        toks = round(sum(int(r.get("tokens") or 0) for r in writes) / 10000, 1)
        lines.append(f"| {day} | {n_runs} | {len(articles)} | {passed} | {len(prs)} | {merged} | {closed} | "
                     f"{skips} | {top} | {quota} | {avg} | {toks} |")
    if pr_states is None:
        lines += ["", "（PR のその後は gh で取得できなかった）"]
    lines += funnel_lines(rows, now)
    nq, nc, verdict = weekly_rule(rows, now, 7, other_quota_days)
    lines += ["", f"週の基準（直近 7 日・navi-brain#170 §7-2）: 枠切れの日 {nq}（Claude 側を含む）・"
              f"上限に届いた日 {nc} → **{verdict}**"
              f"（枠切れ {RULE_QUOTA_DAYS} 日以上で下げる／枠切れ 0 かつ上限 {RULE_CAP_DAYS} 日以上で上げる）"]
    lines += ["", "台帳: K8 の C:\\Users\\AIsys\\k8jobs\\navi-writer\\ledger.jsonl ・ navi-brain#170"]
    return "\n".join(lines) + "\n"


def cmd_report(args, env):
    rows = read_ledger(args.state_dir)
    data = env.gh_json(["pr", "list", "-R", args.repo_slug, "--state", "all",
                        "--search", "\"記事生成\" k8-writer in:title", "--limit", "100",
                        "--json", "number,url,state,createdAt,title"])
    prefix = PR_TITLE.split("{", 1)[0]
    pr_states = ({r.get("url"): r.get("state") for r in data if str(r.get("title") or "").startswith(prefix)}
                 if isinstance(data, list) else None)
    text = build_report(rows, pr_states, env.now(), days=args.days, other_quota_days=mcp_quota_days())
    if not args.post:
        sys.stdout.write(text)
        return 0
    f = Path(args.state_dir) / "report.md"
    f.write_text(text, encoding="utf-8")
    r = env.gh(["issue", "comment", str(args.issue), "-R", args.brain_slug, "--body-file", str(f)])
    print((r.stdout or r.stderr or "").strip())
    return 0 if r.returncode == 0 else 1


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="K8 article lane (navi-brain#170)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--state-dir", required=True)
    r.add_argument("--max-articles", type=int, default=5)
    r.add_argument("--max-calls", type=int, default=10)
    r.add_argument("--max-tokens", type=int, default=MAX_TOKENS)
    r.add_argument("--max-prechecks", type=int, default=40)
    r.add_argument("--max-rewrites", type=int, default=0,
                   help="書き直し待ち (rewrite_queue) から選ぶ上限 (本数に含む)。0 なら新記事だけ")
    r.add_argument("--max-backlog", type=int, default=30,
                   help="出典が揃った未記事の商品 (sourced_backlog) を候補の後ろに足す上限。0 なら足さない")
    r.add_argument("--material-wait-days", type=int, default=MATERIAL_WAIT_DAYS,
                   help="体験談素材が無い商品を 1 回だけ見送って待つ日数 (#4841 B。0 で待たない)")
    r.add_argument("--material-wait-max", type=int, default=MATERIAL_WAIT_MAX,
                   help="1 回の実行で見送る上限 (#4841 B)")
    r.add_argument("--hold-for-material", type=int, default=0,
                   help="今日見送った商品の素材が届いたら同じ日に書けるよう、空けておく枠の上限 (navi-brain#287)")
    r.add_argument("--stock-ahead", type=int, default=STOCK_AHEAD,
                   help="書く順番が来る前に素材を頼んでおく在庫の数 (navi-brain#287)。0 なら頼まない")
    r.add_argument("--arrived-only", action="store_true",
                   help="素材が届いた商品だけを書く (候補は選ばない)")
    r.add_argument("--max-extra-searches", type=int, default=0,
                   help="出典が足りない商品を別の検索 (Exa → Keenable) で探し直す上限 (商品数)。0 なら探さない")
    r.add_argument("--max-listings", type=int, default=100,
                   help="商品名だけで照合した楽天・Yahoo の出品を 1 回で見比べる組の上限。0 なら見比べない")
    r.add_argument("--listing-model", default=None,
                   help="出品の見比べに使う agy のモデル (既定は listing_review.LISTING_MODEL。記事の --model とは別)")
    r.add_argument("--backend", choices=["agy", "ollama"], default="agy")
    r.add_argument("--model", default=DEFAULT_MODEL)
    r.add_argument("--timeout", type=int, default=900)
    r.add_argument("--max-photos", type=int, default=5,
                   help="書き手に直接見せる商品写真の枚数 (0 で見せない・navi-brain#287)")
    r.add_argument("--dry-run", action="store_true")
    r.add_argument("--asin", nargs="*", default=None)
    r.add_argument("--repo-slug", default="omochairo/amazon")
    r.add_argument("--run-id", default="")
    d = sub.add_parser("due", help="今、全部の回・届いた商品だけの回・何もしないのどれか (終了コード DUE_*)")
    d.add_argument("--state-dir", required=True)
    d.add_argument("--max-articles", type=int, default=5)
    d.add_argument("--max-calls", type=int, default=10)
    d.add_argument("--max-tokens", type=int, default=MAX_TOKENS)
    d.add_argument("--model", default=DEFAULT_MODEL)
    d.add_argument("--repo-slug", default="omochairo/amazon")
    p = sub.add_parser("report")
    p.add_argument("--state-dir", required=True)
    p.add_argument("--issue", type=int, required=True)
    p.add_argument("--brain-slug", default="omochairo/amazon-navi-brain")
    p.add_argument("--repo-slug", default="omochairo/amazon")
    p.add_argument("--days", type=int, default=7)
    p.add_argument("--post", action="store_true")
    args = ap.parse_args(argv)
    if args.cmd == "run":
        if args.asin:
            import picture_book_trial
            bad = [a for a in args.asin
                   if not re.fullmatch(r"B0[A-Z0-9]{8}", a) and not picture_book_trial.is_trial(a)]
            if bad:
                ap.error(f"bad ASIN: {bad}")
        return cmd_run(args, Env(repo_slug=args.repo_slug))
    if args.cmd == "due":
        return cmd_due(args, Env(repo_slug=args.repo_slug))
    return cmd_report(args, Env(repo_slug=args.repo_slug))


if __name__ == "__main__":
    sys.exit(main())
