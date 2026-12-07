#!/usr/bin/env python3
"""SNS に届いた返信・メンションを検出して inbox に貯める (返信取りこぼし対策)。

投稿レーン (notify_buffer / notify_threads / notify_bluesky) の裏返し。
届いた反応に気付けず放置になるのを潰す。

チャネル別の実測 (2026-09-05, run 33966085054 の probe):
  threads : 現行 THREADS_ACCESS_TOKEN のまま GET /{media-id}/replies が 200。
            再認可不要。ただし実際に叩くのは `/conversation` (下記)
  bluesky : app.bsky.notification.listNotifications が 200。reply/mention/quote
            を拾える
  x       : **Buffer からは取れない**。Buffer GraphQL の Query root は 13 個
            (account/channel/post/contentItem/idea/postTemplate/metrics/limits)
            しかなく、reply/comment/mention/conversation は型ごと存在しない。
            X 公式 API (GET /2/users/{id}/mentions) が唯一の経路で、2026-02 の
            従量課金移行後は自分のメンション取得が owned read ($0.001/件) 扱い。
            X_BEARER_TOKEN + X_USER_ID が設定されたときだけ有効化する

🚨 出力 — 第三者の本文とハンドルを扱う。**public リポジトリにコミットしない**。
   保存先は sns_inbox_store.inbox_dir() (SNS_INBOX_DIR) で、既定も repo の
   tmp/ を向けてある。標準出力に本文を出すのは --print-digest を明示した
   ときだけ (private リポジトリの Issue へ流す用途を想定)。

使い方:
    python scripts/fetch_sns_replies.py
    python scripts/fetch_sns_replies.py --channels threads,bluesky --lookback-days 14
    python scripts/fetch_sns_replies.py --dry-run          # store を触らない
    python scripts/fetch_sns_replies.py --print-digest     # 新着を Markdown で出す

env:
    SNS_INBOX_DIR          inbox の置き場所 (必須ではないが CI では明示する)
    THREADS_ACCESS_TOKEN         (THREADS_USER_ID は任意 — 無ければ /me から引く)
    BLUESKY_IDENTIFIER / BLUESKY_APP_PASSWORD / BLUESKY_PDS
    X_BEARER_TOKEN / X_USER_ID   (未設定なら x は skip)

exit code:
    0 = 走り切った (新着 0 件も成功)
    1 = 有効化されたチャネルが全滅した (secret 失効の黙殺を防ぐ)
    2 = 有効なチャネルが 1 つも無い
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:  # noqa: BLE001
    pass

import sns_inbox_store as store  # noqa: E402

THREADS_BASE = "https://graph.threads.net/v1.0"
DEFAULT_BLUESKY_PDS = "https://bsky.social"
X_BASE = "https://api.x.com/2"
TIMEOUT = 30

DEFAULT_LOOKBACK_DAYS = 14
# X API v2 の GET /2/users/:id/mentions は start_time に過去7日を超える値を
# 受け付けず、それより古い値を渡すと毎回 HTTP 400 になる。DEFAULT_LOOKBACK_DAYS
# (14日、threads/bluesky 向け) をそのまま渡さず、x だけこの上限でクランプする
# (#8286)
X_MAX_LOOKBACK_DAYS = 7
# ちょうど7日前を計算しても、リクエストが X のサーバーに届くまでの遅延の分だけ
# 実際の経過時間が7日を超えうる (境界値で HTTP 400 になりうる)。数分の安全マー
# ジンを引く
X_LOOKBACK_SAFETY_MARGIN_MINUTES = 5
# Threads の自投稿一覧は 1 ページ最大 25 件。cutoff (lookback) に届くまで
# paging.cursors.after (paging.next) を辿らないと、25 件で頭打ちになって
# lookback が名目どおりに効かない (#7609: 実測ベースで 14 日 ≒ 126 件のところ
# 25 件だと約 2.8 日分しか見えていなかった)。
MAX_OWN_POSTS_PAGE = 25
# ページング全体の安全弁。投稿頻度が想定より跳ねても際限なく辿らない
# (実測 14 日 ≒ 126 件に対して余裕を持たせた値)。
MAX_OWN_POSTS_TOTAL = 300
MAX_REPLIES_PER_POST = 50
# `/conversation` のページ上限 (50 件 × 10 = 500 発言)。今の会話は 1 投稿あたり数件
MAX_CONVERSATION_PAGES = 10
# 自投稿の一覧で届かない元投稿を、自分の返信を探すためだけに読む本数の上限 (1 run)。
# 誤 ignored の過去分 (2026-12 時点で 16 件) を 1 回で直せて、毎 run の呼び出しは
# 未返信の元投稿の数 (数本) で済む
MAX_EXTRA_PARENTS = 50
# 自分の返信を探す窓の最小値 (日)。lookback_days がこれより大きければそちらを使う
RECONCILE_MIN_DAYS = 30
MAX_BLUESKY_NOTIFICATIONS = 100

BLUESKY_INTERESTING = {"reply": "reply", "mention": "mention", "quote": "quote"}


class ChannelError(RuntimeError):
    """そのチャネルが今回は取れなかった (他チャネルは続行する)。

    `status` は HTTP ステータスコード (HTTPError 由来のときだけ)。個々の投稿
    単位の呼び出しで「404 (削除済み) だけ握りつぶし、429/500 のような全体的な
    エラーは re-raise する」判定に使う (#8286)。
    """

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def _request(url: str, *, headers: dict | None = None, payload: dict | None = None) -> dict:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url, data=data, headers=headers or {}, method="POST" if data else "GET",
    )
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            body = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        detail = (e.read().decode("utf-8", "replace") if e.fp else "")[:200]
        raise ChannelError(f"HTTP {e.code}: {detail}", status=e.code) from e
    except urllib.error.URLError as e:
        raise ChannelError(f"network error: {e.reason}") from e
    try:
        parsed = json.loads(body)
    except ValueError as e:
        raise ChannelError("response is not JSON") from e
    if not isinstance(parsed, dict):
        raise ChannelError("response is not a JSON object")
    return parsed


def _cutoff(lookback_days: int) -> datetime:
    return datetime.now(timezone.utc) - timedelta(days=lookback_days)


def _parse_iso(value: str) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    value = value.replace("Z", "+00:00")
    # Threads は `2026-12-05T01:00:00+0000` (コロン無し) で返す。3.10 以下の
    # fromisoformat は読めないので +00:00 に直す (draft ジョブの runner は 3.8)
    if len(value) >= 5 and value[-5] in "+-" and value[-4:].isdigit():
        value = value[:-2] + ":" + value[-2:]
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


# --------------------------------------------------------------------------
# Threads
# --------------------------------------------------------------------------

def resolve_threads_identity(token: str) -> tuple[str, str]:
    """(user_id, username) を返す。

    THREADS_USER_ID は **必須にしない**。同じ値を配置先ごとに secret として
    配って回ると、片方だけ欠けたときに「threads だけ黙って skip」になる
    (実際 amazon-home-ops には ACCESS_TOKEN しか無かった)。トークンがあれば
    /me から引けるので、env は上書き用の任意項目に降格する。
    """
    me = _request(f"{THREADS_BASE}/me?" + urllib.parse.urlencode(
        {"fields": "id,username", "access_token": token},
    ))
    user_id = (os.environ.get("THREADS_USER_ID") or "").strip() or str(me.get("id") or "")
    if not user_id:
        raise ChannelError("/me から user id を取得できなかった")
    return user_id, str(me.get("username") or "")


def fetch_threads(
    lookback_days: int,
    *,
    own_replies: dict[str, tuple[str, str]] | None = None,
    extra_parents: list[str] | tuple[str, ...] = (),
) -> list[dict]:
    """自投稿のスレッドから相手の発言を集める。

    own_replies を渡すと、同じ `/conversation` に載っている **自分の返信** を
    「返信先の id -> (自分の返信の id, timestamp)」で詰めて返す。人がブラウザで
    返したものを answered にするのに使う (sns_inbox_store.mark_answered_on_platform)。

    extra_parents は、自投稿の一覧 (MAX_OWN_POSTS_TOTAL で打ち切り) では届かない
    元投稿の id。inbox に answered でないレコードが残っている元投稿を、自分の返信を
    探すためだけに読む (相手の発言はここからは拾わない — lookback の外のものを
    新着として起票しないため)。
    """
    token = (os.environ.get("THREADS_ACCESS_TOKEN") or "").strip()
    if not token:
        raise ChannelError("THREADS_ACCESS_TOKEN 未設定")

    user_id, own_username = resolve_threads_identity(token)
    cutoff = _cutoff(lookback_days)

    out: list[dict] = []
    seen: set[str] = set()
    for post in _fetch_own_posts(user_id, token, cutoff):
        media_id = str(post["id"])
        seen.add(media_id)
        out.extend(
            _fetch_thread_replies(media_id, token, own_username, cutoff, own_replies=own_replies),
        )
    if own_replies is not None and own_username:
        # 巡回で読んだものを除いてから上限で切る (先に切ると、巡回済みの元投稿が枠を
        # 食って、本当に読みたい古い元投稿が毎回あふれる)
        todo = [m for m in dict.fromkeys(extra_parents) if m and m not in seen]
        for media_id in todo[:MAX_EXTRA_PARENTS]:
            seen.add(media_id)
            # 相手の発言は捨てる (戻り値を使わない)。自分の返信の対応だけ欲しい
            _fetch_thread_replies(media_id, token, own_username, cutoff, own_replies=own_replies)
    return out


def _fetch_own_posts(user_id: str, token: str, cutoff: datetime) -> list[dict]:
    """自投稿を新しい順に、cutoff に届くまでページングして集める。

    Threads は 1 ページ最大 `MAX_OWN_POSTS_PAGE` 件で、`paging.next` に次ページの
    URL がそのまま入っている (access_token 込み)。新しい順なので、cutoff より
    古い投稿に当たった時点で以降は不要 (#7609)。
    """
    posts: list[dict] = []
    url = f"{THREADS_BASE}/{user_id}/threads?" + urllib.parse.urlencode({
        "fields": "id,permalink,timestamp",
        "limit": str(MAX_OWN_POSTS_PAGE),
        "access_token": token,
    })
    while url and len(posts) < MAX_OWN_POSTS_TOTAL:
        payload = _request(url)
        page = [p for p in (payload.get("data") or []) if isinstance(p, dict) and p.get("id")]
        if not page:
            break
        for post in page:
            ts = _parse_iso(str(post.get("timestamp") or ""))
            if ts and ts < cutoff:
                return posts
            posts.append(post)
        next_url = (payload.get("paging") or {}).get("next")
        url = next_url if isinstance(next_url, str) and next_url else ""
    return posts


def _fetch_conversation(media_id: str, token: str) -> list[dict]:
    """`/conversation` を paging.next で辿って全件返す (MAX_CONVERSATION_PAGES まで)。

    1 ページ (MAX_REPLIES_PER_POST) だけだと、会話が長い投稿で自分の返信が
    2 ページ目に落ち、返したのに answered にならない。
    """
    url = f"{THREADS_BASE}/{media_id}/conversation?" + urllib.parse.urlencode({
        "fields": "id,text,username,permalink,timestamp,replied_to",
        "limit": str(MAX_REPLIES_PER_POST),
        "access_token": token,
    })
    items: list[dict] = []
    for _ in range(MAX_CONVERSATION_PAGES):
        payload = _request(url)
        page = [r for r in (payload.get("data") or []) if isinstance(r, dict) and r.get("id")]
        items.extend(page)
        next_url = (payload.get("paging") or {}).get("next")
        if not page or not isinstance(next_url, str) or not next_url or next_url == url:
            break
        url = next_url
    return items


def _fetch_thread_replies(
    media_id: str, token: str, own_username: str, cutoff: datetime,
    *, own_replies: dict[str, tuple[str, str]] | None = None,
) -> list[dict]:
    """1 投稿のスレッド全体から、自分以外の発言を拾う。

    `/replies` ではなく `/conversation` を叩く。**`/replies` は top-level の
    返信しか返さない** (Threads API docs: "only returns the top-level replies")。
    こちらが返信したあとに相手が返してきた発言は depth 2 になるので、
    `/replies` では永久に見えない = 会話が 1 往復で切れる。
    `/conversation` は深さに関係なく flat に全部返す。

    自分の返信を起点に辿ることはできない。`GET /{user-id}/threads` は
    **自分の返信を含まない** (別エッジの /replies が要る) ので、自分の投稿を
    根として会話ごと読むこの形が唯一の経路になる。

    `/conversation` は深さ関係なく flat に返す代わり、**第三者同士の返信も
    混ざる** (A さんが自分のスレッド内で B さんに返した発言など)。
    `replied_to` (返信先の id) を見て、返信先が自分 (根の投稿 or 自分の返信)
    のものだけに絞る (#7609)。
    """
    try:
        items = _fetch_conversation(media_id, token)
    except ChannelError as e:
        # 404 (削除済み投稿) だけはこの1件だけの話なので握りつぶして続行する。
        # 429 (レート制限) / 401 (トークン失効) は全投稿で同じ失敗を繰り返すだけ
        # なので re-raise し、チャネル全体の失敗として上に伝える。ネットワーク
        # エラー (status なし) も同様に系統的な障害の可能性があるため re-raise
        # する。ここで飲み込むと「本当の障害が正常終了 (0件取得)」に化ける (#8286)
        if e.status != 404:
            raise
        print(f"  [threads] {media_id} の replies 取得に失敗: {e}", file=sys.stderr)
        return []

    # id -> username。根の投稿 (media_id) は自分の投稿なので own_username を仕込む。
    username_by_id = {media_id: own_username}
    for item in items:
        username_by_id[str(item["id"])] = str(item.get("username") or "")

    out: list[dict] = []
    for r in items:
        username = str(r.get("username") or "")
        if own_username and username == own_username:
            # 自分の投稿は返信対象ではない。ただし「誰に返したか」は記録する。
            # 判定は replied_to.id の厳密一致だけ — 同じスレッドに自分の返信が
            # あるだけで answered にすると、相手1→自分→相手2 の相手2 まで
            # 返したことになる。cutoff は当てない (古い相手の発言への返信も拾う)。
            if own_replies is not None:
                _note_own_reply(r, own_replies)
            continue
        replied_to = r.get("replied_to") if isinstance(r.get("replied_to"), dict) else {}
        replied_to_id = str(replied_to.get("id") or "")
        # 返信先がこのページに載っている場合だけ判定する。`/conversation` は
        # MAX_REPLIES_PER_POST で切れる (ページングしていない) ので、返信先が
        # 載らないことがある。そこで「知らない = 自分宛でない」と判定すると、
        # **自分の返信への返信を無言で捨てる** (会話が長い投稿ほど起きる)。
        # フィールド欠落時と同じく fail-open にする — 誤って捨てるより多少
        # ノイズが混じる方を選ぶ。
        if replied_to_id and replied_to_id in username_by_id:
            if own_username and username_by_id[replied_to_id] != own_username:
                continue  # 自分宛でない返信 (第三者同士の会話) は拾わない
        text = str(r.get("text") or "").strip()
        if not text:
            continue
        ts = _parse_iso(str(r.get("timestamp") or ""))
        if ts and ts < cutoff:
            continue
        out.append(store.new_record(
            channel="threads",
            kind="reply",
            native_id=str(r["id"]),
            text=text,
            author=username,
            parent_id=media_id,
            permalink=str(r.get("permalink") or ""),
            created_at=str(r.get("timestamp") or ""),
        ))
    return out


def _note_own_reply(item: dict, own_replies: dict[str, tuple[str, str]]) -> None:
    """自分の返信 1 件を own_replies に足す。同じ相手に複数回返したら最も古いものを残す。"""
    replied_to = item.get("replied_to") if isinstance(item.get("replied_to"), dict) else {}
    target = str(replied_to.get("id") or "")
    if not target:
        return
    reply_id = str(item.get("id") or "")
    ts = str(item.get("timestamp") or "")
    cur = own_replies.get(target)
    if cur is not None:
        cur_ts = _parse_iso(cur[1])
        new_ts = _parse_iso(ts)
        if cur_ts is None or new_ts is None or new_ts >= cur_ts:
            return
    own_replies[target] = (reply_id, ts)


def reconcile_parents(records: dict[str, dict], window_days: int) -> list[str]:
    """自分の返信を探しに読む元投稿の id (新しい順)。

    Threads のレコードで answered でなく、相手の発言が window_days 以内のもの。
    ignored も入れる — issue を close すると sync が ignored にするので、
    ブラウザで返したものの大半はここに居る。
    """
    cutoff = _cutoff(window_days)
    picked: list[tuple[str, str]] = []
    for rec in records.values():
        if rec.get("channel") != "threads" or rec.get("status") == store.STATUS_ANSWERED:
            continue
        parent = str(rec.get("parent_id") or "")
        if not parent:
            continue
        ts = _parse_iso(str(rec.get("created_at") or rec.get("detected_at") or ""))
        if ts is None or ts < cutoff:
            continue
        picked.append((ts.isoformat(), parent))
    picked.sort(reverse=True)
    return list(dict.fromkeys(p for _, p in picked))


# --------------------------------------------------------------------------
# Bluesky
# --------------------------------------------------------------------------

def fetch_bluesky(lookback_days: int) -> list[dict]:
    ident = (
        os.environ.get("BLUESKY_IDENTIFIER") or os.environ.get("BLUESKY_HANDLE") or ""
    ).strip()
    pw = (os.environ.get("BLUESKY_APP_PASSWORD") or "").strip()
    if not ident or not pw:
        raise ChannelError("BLUESKY_IDENTIFIER / BLUESKY_APP_PASSWORD 未設定")

    pds = (os.environ.get("BLUESKY_PDS") or DEFAULT_BLUESKY_PDS).rstrip("/")
    session = _request(
        f"{pds}/xrpc/com.atproto.server.createSession",
        payload={"identifier": ident, "password": pw},
    )
    jwt = session.get("accessJwt")
    if not isinstance(jwt, str) or not jwt:
        raise ChannelError("createSession に accessJwt が無い")

    payload = _request(
        f"{pds}/xrpc/app.bsky.notification.listNotifications?limit={MAX_BLUESKY_NOTIFICATIONS}",
        headers={"Authorization": f"Bearer {jwt}"},
    )

    # updateSeen は **呼ばない**。既読を勝手に消すと K さん自身のアプリ側の
    # 未読表示が壊れる。重複は inbox の id で防いでいるので既読操作は不要。
    cutoff = _cutoff(lookback_days)
    out: list[dict] = []
    for n in payload.get("notifications") or []:
        if not isinstance(n, dict):
            continue
        kind = BLUESKY_INTERESTING.get(str(n.get("reason")))
        if not kind:
            continue
        rec = n.get("record") if isinstance(n.get("record"), dict) else {}
        text = str(rec.get("text") or "").strip()
        if not text:
            continue
        created = str(rec.get("createdAt") or n.get("indexedAt") or "")
        ts = _parse_iso(created)
        if ts and ts < cutoff:
            continue
        uri = str(n.get("uri") or "")
        author = n.get("author") if isinstance(n.get("author"), dict) else {}
        handle = str(author.get("handle") or "")
        out.append(store.new_record(
            channel="bluesky",
            kind=kind,
            native_id=uri,
            text=text,
            author=handle,
            parent_id=_bluesky_parent(rec),
            permalink=_bluesky_permalink(handle, uri),
            created_at=created,
        ))
    return out


def _bluesky_parent(record: dict) -> str:
    reply = record.get("reply")
    if not isinstance(reply, dict):
        return ""
    parent = reply.get("parent")
    if isinstance(parent, dict) and isinstance(parent.get("uri"), str):
        return parent["uri"]
    return ""


def _bluesky_permalink(handle: str, uri: str) -> str:
    """at://did/app.bsky.feed.post/<rkey> を bsky.app の URL に直す。"""
    if not handle or not uri.startswith("at://"):
        return ""
    rkey = uri.rsplit("/", 1)[-1]
    return f"https://bsky.app/profile/{handle}/post/{rkey}" if rkey else ""


# --------------------------------------------------------------------------
# X (secret があるときだけ)
# --------------------------------------------------------------------------

def fetch_x(lookback_days: int) -> list[dict]:
    token = (os.environ.get("X_BEARER_TOKEN") or "").strip()
    user_id = (os.environ.get("X_USER_ID") or "").strip()
    if not token or not user_id:
        raise ChannelError(
            "X_BEARER_TOKEN / X_USER_ID 未設定 — X の返信は Buffer からは取れない "
            "(Buffer GraphQL に reply/mention/comment の型が無い)。X 公式 API の "
            "従量課金 (owned read $0.001/件) を有効化した場合のみ動く",
        )

    start = (
        _cutoff(min(lookback_days, X_MAX_LOOKBACK_DAYS))
        + timedelta(minutes=X_LOOKBACK_SAFETY_MARGIN_MINUTES)
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    payload = _request(
        f"{X_BASE}/users/{user_id}/mentions?" + urllib.parse.urlencode({
            "max_results": "50",
            "start_time": start,
            "tweet.fields": "created_at,conversation_id,in_reply_to_user_id,referenced_tweets",
            "expansions": "author_id",
            "user.fields": "username",
        }),
        headers={"Authorization": f"Bearer {token}"},
    )

    users = {
        u.get("id"): u.get("username")
        for u in ((payload.get("includes") or {}).get("users") or [])
        if isinstance(u, dict)
    }
    out: list[dict] = []
    for t in payload.get("data") or []:
        if not isinstance(t, dict) or not t.get("id"):
            continue
        if str(t.get("author_id")) == user_id:
            continue
        handle = str(users.get(t.get("author_id")) or "")
        out.append(store.new_record(
            channel="x",
            kind="mention",
            native_id=str(t["id"]),
            text=str(t.get("text") or "").strip(),
            author=handle,
            parent_id=str(t.get("conversation_id") or ""),
            permalink=f"https://x.com/{handle}/status/{t['id']}" if handle else "",
            created_at=str(t.get("created_at") or ""),
        ))
    return out


FETCHERS = {"threads": fetch_threads, "bluesky": fetch_bluesky, "x": fetch_x}


# --------------------------------------------------------------------------

def render_digest(records: list[dict]) -> str:
    """新着を Markdown にする。private リポジトリの Issue へ流す前提の文面。"""
    if not records:
        return "新着の返信・メンションはありません。"
    lines = [f"未対応の返信・メンション **{len(records)} 件**", ""]
    for r in records:
        head = f"### {r['channel']} / {r['kind']}"
        if r.get("author"):
            head += f" — @{r['author']}"
        lines.append(head)
        lines.append("")
        lines.append(f"- 受信: {r.get('created_at') or '不明'}")
        if r.get("permalink"):
            lines.append(f"- 元投稿: {r['permalink']}")
        lines.append(f"- inbox id: `{r['id']}`")
        lines.append("")
        lines.append("> " + r["text"].replace("\n", "\n> "))
        lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--channels", default="threads,bluesky,x")
    ap.add_argument("--lookback-days", type=int, default=DEFAULT_LOOKBACK_DAYS)
    ap.add_argument("--dry-run", action="store_true", help="store を書き換えない")
    ap.add_argument(
        "--print-digest", action="store_true",
        help="新着を Markdown で標準出力に出す (private な出力先でのみ使うこと)",
    )
    ap.add_argument("--digest-out", default="", help="digest の書き出し先ファイル")
    args = ap.parse_args(argv)

    requested = [c.strip() for c in args.channels.split(",") if c.strip()]
    unknown = [c for c in requested if c not in FETCHERS]
    if unknown:
        print(f"未知の channel: {', '.join(unknown)}", file=sys.stderr)
        return 2

    directory = store.inbox_dir()
    fetched: list[dict] = []
    ok, failed, skipped = [], [], []
    # 人が Threads 上 (ブラウザ) で直接返したもの: 相手の発言の id -> (自分の返信, 時刻)
    threads_own_replies: dict[str, tuple[str, str]] = {}
    threads_ok = False

    for name in requested:
        try:
            if name == "threads":
                items = fetch_threads(
                    args.lookback_days,
                    own_replies=threads_own_replies,
                    extra_parents=reconcile_parents(
                        store.load_records(directory),
                        max(RECONCILE_MIN_DAYS, args.lookback_days),
                    ),
                )
                threads_ok = True
            else:
                items = FETCHERS[name](args.lookback_days)
        except ChannelError as e:
            # secret 未設定は「設計上の skip」、それ以外は「失敗」。両者を混ぜると
            # secret 失効がずっと緑のまま黙殺される (#4793 と同じ形)。
            if "未設定" in str(e):
                skipped.append((name, str(e)))
            else:
                failed.append((name, str(e)))
            print(f"[{name}] skip/fail: {e}", file=sys.stderr)
            continue
        ok.append((name, len(items)))
        fetched.extend(items)

    if not ok and not failed:
        print("有効なチャネルが 1 つも無い", file=sys.stderr)
        return 2

    added = fetched if args.dry_run else store.record_new_items(fetched, directory)

    # 新着を記録したあとに照合する (今回の新着にもう返していれば、それも answered)。
    # Threads の取得が失敗した run では照合しない — 空の対応表で何かを決めない
    answered: list[str] = []
    if threads_ok and threads_own_replies:
        if args.dry_run:
            answered = [
                rid for rid, r in store.load_records(directory).items()
                if r.get("channel") == "threads"
                and r.get("status") != store.STATUS_ANSWERED
                and str(r.get("native_id") or "") in threads_own_replies
            ]
        else:
            answered = store.mark_answered_on_platform("threads", threads_own_replies, directory)

    print(f"inbox: {directory}")
    for name, n in ok:
        print(f"  {name:8s} 取得 {n} 件")
    for name, why in skipped:
        print(f"  {name:8s} skip ({why})")
    for name, why in failed:
        print(f"  {name:8s} FAIL ({why})")
    print(f"新規 {len(added)} 件" + (" (dry-run: 保存していない)" if args.dry_run else ""))
    # 件数だけ (本文・ハンドルは出さない)
    print(f"返信済みを検出 {len(answered)} 件" + (" (dry-run: 保存していない)" if args.dry_run else ""))

    # もう返してある新着は「未対応」の digest に載せない
    answered_set = set(answered)
    digest = render_digest([r for r in added if r.get("id") not in answered_set])
    if args.digest_out:
        with open(args.digest_out, "w", encoding="utf-8") as f:
            f.write(digest)
    if args.print_digest:
        print("\n" + digest)

    # 有効化されたチャネルが全滅したら赤くする。緑のまま止まるレーンを作らない。
    return 1 if failed and not ok else 0


if __name__ == "__main__":
    sys.exit(main())
