#!/usr/bin/env python3
"""配信済み engagement 投稿の反応 (表示回数・いいね・返信など) を取得して記録用 Markdown を作る (#10628)。

amazon-navi-brain#139 の案 0'。X と Threads のどちらで何が効いているかを判定するための
計測で、値は private リポジトリ (amazon-navi-brain#140) にだけ書く。

対象の選び方:
  JST の日付で「N 日前 (既定 3)」に配信した row を測る。時刻の窓 (48〜72h 前) にしないのは、
  GitHub の schedule が数時間遅れて起動するため (2026-10 の実測で 4〜6h)。時刻の窓だと
  run ごとに窓がずれて取りこぼし・二重計測が出るが、日付で区切れば毎日 1 回の run で
  各投稿をちょうど 1 回ずつ測れる。測る時点の経過は約 2.5〜3.5 日。

会話の有無 (Threads だけ):
  各投稿のスレッド全体 (`GET /{media-id}/conversation`) から「相手の返信」と「自分の返信
  (相手宛て)」を数え、JSON の conversation に残す。会話のある投稿の方が伸びるかを比べる
  ため (summarize_conversation_effect.py)。会話は配信の数日後に起きることが多いので、
  定時 run は 3 日後に加えて 7 日後も測る (61-engagement-metrics.yml)。

取得元:
  X       : Buffer GraphQL `post(input:{id}).metrics` (個人用 API キー・insightsRead が要る)。
            Buffer の取り込みは 1 日 1 回なので値は最大 24h 前のもの (metricsUpdatedAt を記録)。
  Threads : Graph API `GET /{media-id}/insights`

🚨 出力の秘匿性 — このスクリプトは public リポジトリの Actions で動く。値は --out の
   ファイルにだけ書き、標準出力には件数と HTTP の結果しか出さない。

使い方:
    python scripts/fetch_engagement_metrics.py --out /tmp/metrics.md
    python scripts/fetch_engagement_metrics.py --days-ago 3 --out /tmp/metrics.md
    python scripts/fetch_engagement_metrics.py --days-ago 10 --source article --out /tmp/metrics.md

記事投稿 (20-sns-publish.yml のリンク付き投稿) は data/sns_published.json の x_posts
(navi-brain#139)・threads_posts・bluesky_posts (#279) から測る。種別は article/<ASIN>。
Bluesky のエンゲージ投稿は X のキューの bluesky_post_id から測る (#279)。

フォロワー数 (navi-brain#279 R1):
  --followers を付けると投稿ではなくアカウントのフォロワー数を取り、
  `<!-- follower-counts-json -->` を付けて --out に書く (61 の定時 run で 1 日 1 回)。
  Threads は threads_insights の followers_count、Bluesky は公開 AppView の getProfile。

env:
    BUFFER_ACCESS_TOKEN                    X の取得に必要
    THREADS_ACCESS_TOKEN                   Threads の取得に必要

exit code:
    0 = 全件取得できた (対象 0 件も含む)
    1 = 取得に失敗した投稿がある (Markdown は失敗行込みで書き出す)
    2 = 必要な token が未設定 (黙って緑にしない: secret 失効でレーンが黙って死ぬのを防ぐ)
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:  # noqa: BLE001
    pass

REPO_ROOT = Path(__file__).resolve().parent.parent
QUEUE_X = REPO_ROOT / "data" / "engagement_queue_x.jsonl"
QUEUE_THREADS = REPO_ROOT / "data" / "engagement_queue_threads.jsonl"
SNS_PUBLISHED = REPO_ROOT / "data" / "sns_published.json"
DIAGRAM_POSTS = REPO_ROOT / "data" / "diagram_posts.json"

BUFFER_GRAPHQL_URL = "https://api.buffer.com/"
THREADS_BASE = "https://graph.threads.net/v1.0"
# Bluesky は公開の AppView から数を読む (キー不要。navi-brain#273)
BLUESKY_GET_POSTS = "https://public.api.bsky.app/xrpc/app.bsky.feed.getPosts"
BLUESKY_GET_PROFILE = "https://public.api.bsky.app/xrpc/app.bsky.actor.getProfile"
BLUESKY_COLUMNS = {"likeCount": "いいね", "repostCount": "リポスト", "replyCount": "返信", "quoteCount": "引用"}
THREADS_METRICS = ("views", "likes", "replies", "reposts", "quotes", "shares")
# 表の列。X と Threads で呼び名が違うものを同じ列に揃える (Buffer の正規化名 → 列名)。
X_COLUMNS = {
    "impressions": "表示", "reactions": "いいね", "comments": "返信",
    "reposts": "リポスト", "clicks": "クリック", "engagementRate": "反応率%",
}
THREADS_COLUMNS = {
    "views": "表示", "likes": "いいね", "replies": "返信",
    "reposts": "リポスト", "quotes": "引用", "shares": "シェア",
}
# Pinterest も Buffer の metrics から取る (navi-brain#273)。保存 (saves) は Pinterest だけの指標
PINTEREST_COLUMNS = {**X_COLUMNS, "saves": "保存"}
COLUMNS = ("表示", "いいね", "返信", "リポスト", "引用", "シェア", "クリック", "反応率%", "保存")
# 会話の列 (Threads だけ。/conversation から数える)。「返信」列は Meta の insights の値で、
# 上の階層の返信しか数えない [推] ので、往復の有無は別に数える。
CONVERSATION_COLUMNS = {"相手の返信": "other_replies", "自分の返信": "own_replies"}
CONVERSATION_PAGE = 50
CONVERSATION_MAX_PAGES = 10

JST = timezone(timedelta(hours=9))
TIMEOUT = 30
TEXT_HEAD = 40


def _parse_ts(value) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        d = datetime.fromisoformat(value)
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def load_rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def select_rows(rows: list[dict], target: date) -> list[dict]:
    """JST の日付が target の日に配信され、その SNS の post_id を持つ row を配信順に返す。

    post_id が null の row (X を休む枠で Bluesky にだけ流した row, #10628) は X に
    出ていないので測らない。
    """
    picked = []
    for r in rows:
        at = _parse_ts(r.get("published_at"))
        pid = r.get("post_id")
        if at is None or not isinstance(pid, str) or not pid:
            continue
        if at.astimezone(JST).date() == target:
            picked.append((at, r))
    picked.sort(key=lambda t: t[0])
    return [r for _, r in picked]


def _http(req: urllib.request.Request) -> tuple[int, dict | None]:
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            raw = resp.read().decode("utf-8", "replace")
            status = resp.status
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace") if e.fp else ""
        status = e.code
    except Exception:  # noqa: BLE001 — 種別は呼び出し側で「取得失敗」に丸める
        return 0, None
    try:
        return status, json.loads(raw)
    except ValueError:
        return status, None


def fetch_buffer_metrics(post_id: str, token: str, columns: dict | None = None,
                         keep_unknown: bool = False) -> tuple[dict | None, str]:
    """(列名 → 値, metricsUpdatedAt) を返す。失敗は (None, 失敗の種別)。

    keep_unknown=True は表に無い指標も type 名のまま残す (Pinterest でどの指標が返るかを
    JSON に残して確かめるため。表には出ない)。
    """
    columns = columns or X_COLUMNS
    query = (
        "query { post(input: { id: %s }) { metrics { type value } metricsUpdatedAt } }"
        % json.dumps(post_id)
    )
    req = urllib.request.Request(
        BUFFER_GRAPHQL_URL,
        data=json.dumps({"query": query}).encode("utf-8"),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        method="POST",
    )
    status, payload = _http(req)
    if status != 200 or not isinstance(payload, dict):
        return None, f"http={status}"
    if payload.get("errors"):
        codes = sorted({
            str(((e or {}).get("extensions") or {}).get("code"))
            for e in payload["errors"] if isinstance(e, dict)
        })
        return None, "errors=" + ",".join(codes)
    post = (payload.get("data") or {}).get("post") or {}
    values = {}
    for m in post.get("metrics") or []:
        if not isinstance(m, dict):
            continue
        if m.get("type") in columns:
            values[columns[m["type"]]] = m.get("value")
        elif keep_unknown and m.get("type"):
            values[str(m["type"])] = m.get("value")
    return values, str(post.get("metricsUpdatedAt") or "")


def fetch_bluesky_metrics(uri: str, _token: str = "") -> tuple[dict | None, str]:
    """Bluesky の投稿 (at:// の URI) のいいね・リポスト・返信・引用の数。失敗は (None, 種別)。"""
    req = urllib.request.Request(
        BLUESKY_GET_POSTS + "?" + urllib.parse.urlencode({"uris": uri}),
        headers={"Accept": "application/json"},
    )
    status, payload = _http(req)
    if status != 200 or not isinstance(payload, dict):
        return None, f"http={status}"
    posts = payload.get("posts") or []
    if not posts or not isinstance(posts[0], dict):
        return None, "not_found"
    return {col: posts[0].get(key) for key, col in BLUESKY_COLUMNS.items()}, ""


def fetch_threads_insights(media_id: str, token: str) -> tuple[dict | None, str]:
    q = urllib.parse.urlencode({"metric": ",".join(THREADS_METRICS), "access_token": token})
    req = urllib.request.Request(f"{THREADS_BASE}/{media_id}/insights?{q}", method="GET")
    status, payload = _http(req)
    if status != 200 or not isinstance(payload, dict):
        code = ""
        if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
            code = f" code={payload['error'].get('code')}"
        return None, f"http={status}{code}"
    values = {}
    for m in payload.get("data") or []:
        if not isinstance(m, dict) or m.get("name") not in THREADS_COLUMNS:
            continue
        v = None
        if isinstance(m.get("total_value"), dict):
            v = m["total_value"].get("value")
        elif m.get("values"):
            v = (m["values"][0] or {}).get("value")
        values[THREADS_COLUMNS[m["name"]]] = v
    return values, ""


def fetch_threads_followers(token: str) -> tuple[int | None, str]:
    """Threads のフォロワー数 (threads_insights の followers_count)。失敗は (None, 種別)。"""
    q = urllib.parse.urlencode({"metric": "followers_count", "access_token": token})
    status, payload = _http(urllib.request.Request(f"{THREADS_BASE}/me/threads_insights?{q}", method="GET"))
    if status != 200 or not isinstance(payload, dict):
        code = ""
        if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
            code = f" code={payload['error'].get('code')}"
        return None, f"http={status}{code}"
    for m in payload.get("data") or []:
        if not isinstance(m, dict) or m.get("name") != "followers_count":
            continue
        v = None
        if isinstance(m.get("total_value"), dict):
            v = m["total_value"].get("value")
        elif m.get("values"):
            v = (m["values"][-1] or {}).get("value")
        if isinstance(v, int):
            return v, ""
    return None, "no_value"


def fetch_bluesky_followers(actor: str) -> tuple[int | None, str]:
    """Bluesky のフォロワー数 (公開 AppView の getProfile・キー不要)。"""
    if not actor:
        return None, "no_actor"
    req = urllib.request.Request(
        BLUESKY_GET_PROFILE + "?" + urllib.parse.urlencode({"actor": actor}),
        headers={"Accept": "application/json"},
    )
    status, payload = _http(req)
    if status != 200 or not isinstance(payload, dict):
        return None, f"http={status}"
    v = payload.get("followersCount")
    return (v, "") if isinstance(v, int) else (None, "no_value")


_DID_RE = re.compile(r"^at://(did:[a-z]+:[A-Za-z0-9._:%-]+)/")


def find_bluesky_actor() -> str:
    """自分の Bluesky の DID を、記録済みの投稿 URI (at://did:.../...) から拾う。

    61 は Bluesky の鍵を持たない (反応は公開 AppView から読む) ので、ログインせずに済む
    よう記録から取る。環境変数 BLUESKY_ACTOR があればそれを優先する。
    """
    env = (os.environ.get("BLUESKY_ACTOR") or "").strip()
    if env:
        return env
    rows = load_bluesky_engagement_rows(QUEUE_X)
    rows += load_diagram_rows(DIAGRAM_POSTS, "bluesky")
    rows += load_article_rows(SNS_PUBLISHED, "bluesky_posts", "bluesky")
    for r in rows:
        m = _DID_RE.match(str(r.get("post_id") or ""))
        if m:
            return m.group(1)
    return ""


def collect_followers(threads_token: str) -> list[dict]:
    """SNS ごとのフォロワー数。取れない SNS は value=None と理由を残す (#279 R1)。"""
    out = []
    v, note = fetch_threads_followers(threads_token)
    out.append({"channel": "Threads", "followers": v, "note": note})
    v, note = fetch_bluesky_followers(find_bluesky_actor())
    out.append({"channel": "Bluesky", "followers": v, "note": note})
    return out


def build_followers_markdown(counts: list[dict], fetched_at: datetime) -> str:
    day = fetched_at.astimezone(JST).date().isoformat()
    lines = [
        f"## フォロワー数（{day} JST）",
        "",
        "| SNS | フォロワー |",
        "|---|---:|",
    ]
    for c in counts:
        val = _fmt(c["followers"]) if c["followers"] is not None else f"取得失敗 ({c['note']})"
        lines.append(f"| {c['channel']} | {val} |")
    lines += [
        "",
        "X・Pinterest はまだ取っていない（navi-brain#279 R1）。",
        "",
        "<!-- follower-counts-json",
        json.dumps({"date": day, "fetched_at": fetched_at.isoformat(timespec="seconds"), "counts": counts},
                   ensure_ascii=False),
        "-->",
        "",
    ]
    return "\n".join(lines)


def resolve_threads_username(token: str) -> tuple[str, str]:
    """(自分のユーザー名, 失敗の種別) を返す。会話の「自分の発言」を見分けるのに使う。"""
    q = urllib.parse.urlencode({"fields": "username", "access_token": token})
    status, payload = _http(urllib.request.Request(f"{THREADS_BASE}/me?{q}", method="GET"))
    name = str((payload or {}).get("username") or "") if isinstance(payload, dict) else ""
    if status != 200 or not name:
        return "", f"me http={status}"
    return name, ""


def count_conversation(media_id: str, items: list[dict], own_username: str) -> dict:
    """/conversation の発言を数える。

    other_replies    自分以外の発言の数
    own_replies      自分の発言のうち、返信先が自分以外のもの (相手への返信)
    own_self_replies 自分の発言のうち、返信先が自分のもの (連投・補足)。会話に数えない
    has_conversation 相手の返信と、相手への自分の返信の両方がある (往復が成立した)

    返信先がページに載っていない自分の発言は、相手への返信とみなす (根の投稿は自分なので
    根への返信は載っていなくても自分宛てと分かる)。
    """
    owner = {media_id: own_username}
    for it in items:
        owner[str(it.get("id") or "")] = str(it.get("username") or "")
    other = own = self_ = 0
    for it in items:
        if str(it.get("username") or "") != own_username:
            other += 1
            continue
        target = str(((it.get("replied_to") or {}) if isinstance(it.get("replied_to"), dict) else {}).get("id") or "")
        if target and owner.get(target) == own_username:
            self_ += 1
        else:
            own += 1
    return {
        "other_replies": other,
        "own_replies": own,
        "own_self_replies": self_,
        "has_conversation": other > 0 and own > 0,
    }


def fetch_threads_conversation(media_id: str, token: str, own_username: str) -> tuple[dict | None, str]:
    """(count_conversation の結果, 失敗の種別) を返す。paging.next を辿る。"""
    if not own_username:
        return None, "own username unknown"
    url = f"{THREADS_BASE}/{media_id}/conversation?" + urllib.parse.urlencode({
        "fields": "id,username,replied_to",
        "limit": str(CONVERSATION_PAGE),
        "access_token": token,
    })
    items: list[dict] = []
    for _ in range(CONVERSATION_MAX_PAGES):
        status, payload = _http(urllib.request.Request(url, method="GET"))
        if status != 200 or not isinstance(payload, dict):
            return None, f"conversation http={status}"
        page = [r for r in (payload.get("data") or []) if isinstance(r, dict) and r.get("id")]
        items.extend(page)
        nxt = (payload.get("paging") or {}).get("next")
        if not page or not isinstance(nxt, str) or not nxt or nxt == url:
            break
        url = nxt
    return count_conversation(media_id, items, own_username), ""


def _fmt(v) -> str:
    if v is None:
        return "-"
    if isinstance(v, float) and not v.is_integer():
        return f"{v:.1f}"
    return str(int(v)) if isinstance(v, (int, float)) else str(v)


def _head(text: str) -> str:
    s = " ".join((text or "").split()).replace("|", "｜")
    return s if len(s) <= TEXT_HEAD else s[: TEXT_HEAD - 1] + "…"


def build_markdown(
    target: date, records: list[dict], fetched_at: datetime, source: str = "all", days_ago: int = 3,
    channel_filter: str = "all",
) -> str:
    scope = {"article": "（記事投稿のみ）", "engagement": "（記事・図解投稿を除く）", "diagram": "（図解投稿のみ）"}.get(source, "")
    if channel_filter != "all":
        scope += f"（{channel_filter} のみ）"
    # 既定の 3 日後は見出しを変えない (過去のコメントと並べて読めるように)
    remeasure = "" if days_ago == 3 else f"（{days_ago} 日後の再測定）"
    conv_cols = tuple(CONVERSATION_COLUMNS)
    all_cols = COLUMNS + conv_cols
    lines = [
        f"## {target.isoformat()}（JST）に配信した分{scope}{remeasure}",
        "",
        f"取得: {fetched_at.astimezone(JST).strftime('%Y-%m-%d %H:%M')} JST",
        "",
        "| SNS | 配信 | 種別 | 本文 | " + " | ".join(all_cols) + " |",
        "|---|---|---|---|" + "---:|" * len(all_cols),
    ]
    for rec in records:
        cat = f"{rec['category'] or '-'}/{rec['subcategory'] or '-'}"
        conv = rec.get("conversation")
        conv_cells = [
            _fmt(conv.get(key)) if isinstance(conv, dict) else "-"
            for key in CONVERSATION_COLUMNS.values()
        ]
        if rec["metrics"] is None:
            cells = ["取得失敗"] + [""] * (len(COLUMNS) - 1)
        else:
            cells = [_fmt(rec["metrics"].get(c)) for c in COLUMNS]
        lines.append(
            f"| {rec['channel']} | {rec['published_jst']} | {cat} | {_head(rec['text'])} | "
            + " | ".join(cells + conv_cells) + " |"
        )
    if not records:
        lines.append("| - | - | - | 対象の投稿なし | " + " | ".join([""] * len(all_cols)) + " |")
    lines += [
        "",
        "Bluesky の値は公開の AppView から取った累計（表示数は無い）。"
        "X・Pinterest の値は Buffer の取り込み時点（1 日 1 回）のもの。Threads の表示・シェアは Meta 側で「開発中」扱いの指標。",
        "「相手の返信」「自分の返信」は Threads のスレッド全体（返信の返信を含む）から数えた値。"
        "自分の連投・補足は数えない。X は取れないので「-」。",
        "",
        "<!-- engagement-metrics-json",
        json.dumps(
            {"target_date": target.isoformat(), "days_ago": days_ago, "channel": channel_filter,
             "records": records},
            ensure_ascii=False,
        ),
        "-->",
        "",
    ]
    return "\n".join(lines)


def load_article_rows(path: Path, key: str = "x_posts", channel: str = "x") -> list[dict]:
    """sns_published.json の x_posts / threads_posts / bluesky_posts を engagement の row と
    同じ形にして返す (navi-brain#139・#279)。

    記事投稿 (20-sns-publish.yml) は engagement のキューに載らないので、
    pick_sns_target.py --x-post-file / --post-file が記録した投稿 ID から測る。
    Bluesky の post_id は at:// の URI。
    """
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    posts = state.get(key) if isinstance(state, dict) else None
    if not isinstance(posts, dict):
        return []
    rows = []
    for asin, rec in posts.items():
        if not isinstance(rec, dict):
            continue
        rows.append({
            "id": f"article-{channel}-{asin}",
            "post_id": rec.get("post_id"),
            "published_at": rec.get("published_at"),
            "category": "article",
            "subcategory": asin,
            "text": rec.get("text") or "",
        })
    return rows


def load_diagram_rows(path: Path, channel: str) -> list[dict]:
    """diagram_posts.json (69-diagram-post.yml) の投稿を engagement の row と同じ形にして返す。

    channel は "x" / "threads" / "pinterest"。種別は diagram/<記事の slug> (amazon-navi-brain#140)。
    Pinterest の記録は本文を持たないので、題 (無ければボード名) を本文の欄に出す。
    Bluesky は投稿 ID の代わりに at:// の URI を持つ。
    書き方 (variant)・試し投稿の印 (trial)・Threads の返信の有無 (reply_ok) も行に残し、
    週次の比較が #140 の JSON だけで書き方別に分けられるようにする (navi-brain#273)。
    試し投稿は SNS ごとの記録に実際の投稿時刻 (published_at) を持つので、そちらを優先する。
    """
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    posts = state.get("posted") if isinstance(state, dict) else None
    if not isinstance(posts, dict):
        return []
    rows = []
    for wp_id, rec in posts.items():
        if not isinstance(rec, dict) or not isinstance(rec.get(channel), dict):
            continue
        ch = rec[channel]
        row = {
            "id": f"diagram-{channel}-{wp_id}",
            "post_id": ch.get("uri") if channel == "bluesky" else ch.get("post_id"),
            "published_at": ch.get("published_at") or rec.get("published_at"),
            "category": "diagram",
            "subcategory": rec.get("slug") or str(wp_id),
            "text": ch.get("text") or ch.get("title") or ch.get("board") or "",
            "variant": ch.get("variant"),
            "trial": bool(ch.get("trial") or rec.get("note")),
        }
        if ch.get("variant") == "title_reply":
            # リンクは返信にしか無い。返信に失敗した投稿はリンク無しなので比べる対象から外す
            row["reply_ok"] = bool(ch.get("reply_id"))
        rows.append(row)
    return rows


def load_bluesky_engagement_rows(path: Path) -> list[dict]:
    """X のキューの row のうち Bluesky に出したもの (bluesky_post_id) を Bluesky の row にする (#279)。

    30-sns-engagement.yml は X のキューを Bluesky だけに流す枠 (#10628) と、X と同じ本文を
    Bluesky にも流す mirror を持つ。どちらも bluesky_post_id (at:// の URI) が残る。
    """
    rows = []
    for r in load_rows(path):
        uri = r.get("bluesky_post_id")
        if not isinstance(uri, str) or not uri:
            continue
        rows.append({
            "id": r.get("id"),
            "post_id": uri,
            "published_at": r.get("published_at"),
            "category": r.get("category"),
            "subcategory": r.get("subcategory"),
            "text": r.get("text") or "",
        })
    return rows


SOURCES = ("all", "engagement", "article", "diagram")
CHANNEL_FILTERS = ("all", "X", "Threads", "Pinterest", "Bluesky")


def collect(target: date, x_token: str, threads_token: str, source: str = "all",
            channel_filter: str = "all") -> list[dict]:
    """source="article" は記事投稿だけ、"engagement" は従来の engagement 投稿だけを測る。

    過去の日付を記事投稿だけ取り直すときに、engagement の行を #140 に二重に載せないため。
    """
    x_rows: list[dict] = []
    threads_rows: list[dict] = []
    pin_rows: list[dict] = []
    bsky_rows: list[dict] = []
    if source in ("all", "engagement"):
        x_rows += load_rows(QUEUE_X)
        threads_rows += load_rows(QUEUE_THREADS)
        bsky_rows += load_bluesky_engagement_rows(QUEUE_X)
    if source in ("all", "article"):
        x_rows += load_article_rows(SNS_PUBLISHED)
        threads_rows += load_article_rows(SNS_PUBLISHED, "threads_posts", "threads")
        bsky_rows += load_article_rows(SNS_PUBLISHED, "bluesky_posts", "bluesky")
    if source in ("all", "diagram"):
        x_rows += load_diagram_rows(DIAGRAM_POSTS, "x")
        threads_rows += load_diagram_rows(DIAGRAM_POSTS, "threads")
        pin_rows += load_diagram_rows(DIAGRAM_POSTS, "pinterest")
        bsky_rows += load_diagram_rows(DIAGRAM_POSTS, "bluesky")
    records = []
    own_username: str | None = None  # Threads の対象が 1 件以上あるときだけ /me を引く
    me_note = ""
    for channel, rows, token, fetch in (
        ("X", x_rows, x_token, fetch_buffer_metrics),
        ("Threads", threads_rows, threads_token, fetch_threads_insights),
        ("Pinterest", pin_rows, x_token,
         lambda pid, tok: fetch_buffer_metrics(pid, tok, PINTEREST_COLUMNS, keep_unknown=True)),
        ("Bluesky", bsky_rows, "", fetch_bluesky_metrics),
    ):
        if channel_filter not in ("all", channel):
            continue
        for row in select_rows(rows, target):
            metrics, note = fetch(row["post_id"], token)
            at = _parse_ts(row["published_at"])
            conversation, conv_note = None, ""
            if channel == "Threads":
                if own_username is None:
                    own_username, me_note = resolve_threads_username(token)
                if own_username:
                    conversation, conv_note = fetch_threads_conversation(row["post_id"], token, own_username)
                else:
                    conv_note = me_note
            records.append({
                "channel": channel,
                "id": row.get("id"),
                "post_id": row["post_id"],
                "published_jst": at.astimezone(JST).strftime("%H:%M") if at else "",
                "category": row.get("category"),
                "subcategory": row.get("subcategory"),
                "text": row.get("text") or "",
                "metrics": metrics,
                "note": note,
                "conversation": conversation,
                "conversation_note": conv_note,
                **{k: row[k] for k in ("variant", "trial", "reply_ok") if k in row},
            })
    return records


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True, type=Path, help="記録用 Markdown の書き出し先 (値はここにだけ書く)")
    ap.add_argument("--days-ago", type=int, default=3, help="JST で何日前に配信した分を測るか (既定 3)")
    ap.add_argument("--source", choices=SOURCES, default="all",
                    help="測る投稿: all (既定) / engagement / article (記事投稿だけ)")
    ap.add_argument("--channel", choices=CHANNEL_FILTERS, default="all",
                    help="測る SNS を 1 つに絞る (Pinterest の 14・30 日後の再測定用)")
    ap.add_argument("--followers", action="store_true",
                    help="投稿ではなくフォロワー数を取って --out に書く (navi-brain#279 R1)")
    args = ap.parse_args(argv)

    x_token = (os.environ.get("BUFFER_ACCESS_TOKEN") or "").strip()
    threads_token = (os.environ.get("THREADS_ACCESS_TOKEN") or "").strip()

    if args.followers:
        if not threads_token:
            print("::error::THREADS_ACCESS_TOKEN が未設定 — フォロワー数を取得できない")
            return 2
        now = datetime.now(timezone.utc)
        counts = collect_followers(threads_token)
        args.out.write_text(build_followers_markdown(counts, now), encoding="utf-8")
        bad = [c for c in counts if c["followers"] is None]
        # 値は出さない。どの SNS が取れなかったかだけ
        print(f"followers: channels={len(counts)} failed={len(bad)}")
        for c in bad:
            print(f"::warning::[{c['channel']}] フォロワー数の取得失敗 ({c['note']})")
        return 1 if bad else 0

    # 記事投稿も Threads に出しているので (#279)、Threads を測るときは常に token が要る。
    # Bluesky は公開の AppView から読むのでキーは要らない
    needed = [("BUFFER_ACCESS_TOKEN", x_token)] if args.channel in ("all", "X", "Pinterest") else []
    if args.channel in ("all", "Threads"):
        needed.append(("THREADS_ACCESS_TOKEN", threads_token))
    missing = [n for n, v in needed if not v]
    if missing:
        print(f"::error::{', '.join(missing)} が未設定 — 反応を取得できない")
        return 2

    now = datetime.now(timezone.utc)
    target = now.astimezone(JST).date() - timedelta(days=args.days_ago)
    records = collect(target, x_token, threads_token, args.source, args.channel)
    args.out.write_text(build_markdown(target, records, now, args.source, args.days_ago, args.channel),
                        encoding="utf-8")

    failed = [r for r in records if r["metrics"] is None]
    # 会話の取得だけの失敗は insights の値を残して warning に留める (赤にはしない)。
    # token 失効なら insights も落ちるので、そちらで赤になる
    conv_failed = [r for r in records if r.get("conversation_note")]
    for r in conv_failed:
        print(f"::warning::[{r['channel']}] 会話の取得失敗 ({r['conversation_note']})")
    by_channel = {}
    for r in records:
        by_channel[r["channel"]] = by_channel.get(r["channel"], 0) + 1
    print(f"target={target.isoformat()} posts={len(records)} by_channel={by_channel} failed={len(failed)}")
    for r in failed:
        # 値は出さない。どの SNS がなぜ落ちたかだけ。
        print(f"::warning::[{r['channel']}] 取得失敗 ({r['note']})")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
