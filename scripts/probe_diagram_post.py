"""omcha.jp の図解画像 + 記事リンクを SNS に画像付きで出せるかを 1 本ずつ確かめる (amazon-navi-brain#140)。

図解投稿の仕組みを作る前の「確かめ」用。workflow 68 から 1 回 1 SNS で手動起動する。

  python scripts/probe_diagram_post.py --channel x --image-url URL --link URL --text TEXT --alt ALT
  python scripts/probe_diagram_post.py --channel x ... --live      # 本当に投稿する

どの SNS も、まず runner から画像を取れるか (Cloudflare に弾かれないか) を確かめる。
--live を付けないときは、公開せずに「画像を受け付けるか」だけを確かめる:
  x        : Buffer の createPost を saveToDraft=true で送る (Buffer の下書きに 1 件残る。X には出ない)
  threads  : 画像の container を作り、Meta が画像を取り込めたか (status) を見る。publish しない
  bluesky  : 画像を uploadBlob するだけ。投稿しない
  pinterest: Buffer の createPost を saveToDraft=true で送る (ボード・題・リンク先を付ける)。
             チャンネルとボードは Buffer の API から探す (--board で名前を指定。無ければ最初のボード)
--live のときは、それぞれ 1 本だけ公開する。

env:
  x       : BUFFER_ACCESS_TOKEN, BUFFER_X_CHANNEL_ID
  threads : THREADS_ACCESS_TOKEN, THREADS_USER_ID
  bluesky : BLUESKY_IDENTIFIER (旧 BLUESKY_HANDLE), BLUESKY_APP_PASSWORD
  pinterest: BUFFER_ACCESS_TOKEN

exit code: 0 = 確かめた操作が成功 / 1 = 失敗 / 2 = 入力・env の不足
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

from _x_text import X_LIMIT, weighted_len  # noqa: E402

CHANNELS = ("x", "threads", "bluesky", "pinterest")
BLUESKY_TEXT_LIMIT = 300
BLUESKY_BLOB_MAX = 1_000_000
THREADS_TEXT_LIMIT = 500
PINTEREST_TEXT_LIMIT = 500     # ピンの説明
PINTEREST_TITLE_LIMIT = 100
IMAGE_MAX = 5_000_000          # X の画像の上限 (5MB) に合わせる。図解は 0.4MB 前後
UA = "omochairo-diagram-probe/1.0 (+https://navi.omcha.jp)"
THREADS_POLL_SECONDS = 5
THREADS_POLL_MAX = 12          # 最大 60 秒 container の status を待つ


def build_text(text: str, link: str, channel: str = "") -> str:
    # Pinterest はリンクをピンのリンク先 (url) に付けるので、説明には入れない
    if channel == "pinterest":
        return text.strip()
    return f"{text.strip()}\n\n{link.strip()}"


def check_text(channel: str, full: str) -> str | None:
    """文字数の上限を超えていたら理由を返す。"""
    if channel == "x" and weighted_len(full) > X_LIMIT:
        return f"X の上限 {X_LIMIT} (重み付き) を超えた: {weighted_len(full)}"
    if channel == "threads" and len(full) > THREADS_TEXT_LIMIT:
        return f"Threads の上限 {THREADS_TEXT_LIMIT} を超えた: {len(full)}"
    if channel == "bluesky" and len(full) > BLUESKY_TEXT_LIMIT:
        return f"Bluesky の上限 {BLUESKY_TEXT_LIMIT} を超えた: {len(full)}"
    if channel == "pinterest" and len(full) > PINTEREST_TEXT_LIMIT:
        return f"Pinterest の上限 {PINTEREST_TEXT_LIMIT} を超えた: {len(full)}"
    return None


def fetch_image(url: str) -> tuple[bytes, str]:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as resp:
        blob = resp.read()
        ctype = resp.headers.get("Content-Type", "").split(";")[0].strip()
        cf = resp.headers.get("cf-cache-status", "-")
    print(f"[image] fetched {len(blob)} bytes type={ctype} cf-cache-status={cf}")
    return blob, ctype


def link_facet(full: str, link: str) -> dict:
    """Bluesky の本文のリンクを押せるようにする facet (位置は UTF-8 のバイト数)。"""
    start_char = full.rindex(link)
    b_start = len(full[:start_char].encode("utf-8"))
    b_end = b_start + len(link.encode("utf-8"))
    return {
        "index": {"byteStart": b_start, "byteEnd": b_end},
        "features": [{"$type": "app.bsky.richtext.facet#link", "uri": link}],
    }


def jpeg_size(blob: bytes) -> tuple[int, int] | None:
    """JPEG の幅と高さ (SOF マーカーから読む)。読めなければ None。"""
    i = 2
    n = len(blob)
    if blob[:2] != b"\xff\xd8":
        return None
    while i + 9 < n:
        if blob[i] != 0xFF:
            i += 1
            continue
        marker = blob[i + 1]
        if marker in (0xC0, 0xC1, 0xC2):
            h = int.from_bytes(blob[i + 5:i + 7], "big")
            w = int.from_bytes(blob[i + 7:i + 9], "big")
            return w, h
        seg_len = int.from_bytes(blob[i + 2:i + 4], "big")
        i += 2 + seg_len
    return None


# ---------------------------------------------------------------- X (Buffer)

def buffer_input(channel_id: str, full: str, image_url: str, alt: str, live: bool) -> dict:
    return {
        "channelId": channel_id,
        "text": full,
        "assets": [{"image": {"url": image_url, "metadata": {"altText": alt}}}],
        "schedulingType": "automatic",
        "mode": "shareNow",
        "saveToDraft": not live,
        "source": "omochairo-diagram-probe",
        "aiAssisted": False,
        "metadata": {"twitter": {"thread": []}},
    }


def run_x(args, full: str) -> int:
    import notify_buffer as nb
    token = os.environ.get("BUFFER_ACCESS_TOKEN")
    channel_id = os.environ.get("BUFFER_X_CHANNEL_ID")
    if not token or not channel_id:
        print("BUFFER_ACCESS_TOKEN / BUFFER_X_CHANNEL_ID が要る", file=sys.stderr)
        return 2
    variables = {"input": buffer_input(channel_id, full, args.image_url, args.alt, args.live)}
    result = nb.graphql_request(token, nb.CREATE_POST_MUTATION, variables)
    label = "X live" if args.live else "X draft"
    if not nb.report(result, label):
        return 1
    print(f"[{label}] post_id={nb.posted_id(result)}")
    return 0


# ---------------------------------------------------------------- Pinterest (Buffer)

ORGS_QUERY = "query { account { organizations { id } } }"
CHANNELS_QUERY = """
query Channels($org: OrganizationId!) {
  channels(input: { organizationId: $org }) { id service name }
}
""".strip()
BOARDS_QUERY = """
query Boards($id: ChannelId!) {
  channel(input: { id: $id }) {
    metadata { ... on PinterestMetadata { boards { serviceId name } } }
  }
}
""".strip()


def pin_title(title: str | None, text: str) -> str:
    """ピンの題。指定が無ければ本文の 1 行目 (先頭の記号は外す)。"""
    lines = text.strip().splitlines()
    t = (title or "").strip() or (lines[0].lstrip("📌 ").strip() if lines else "")
    return t[:PINTEREST_TITLE_LIMIT]


def choose_board(boards: list[dict], name: str | None) -> dict | None:
    if not boards:
        return None
    if not name:
        return boards[0]
    for b in boards:
        if b.get("name") == name:
            return b
    return None


def find_pinterest(token: str, graphql) -> tuple[str | None, list[dict], str]:
    """(チャンネル ID, ボード一覧, 失敗の理由) を返す。"""
    r = graphql(token, ORGS_QUERY, {})
    orgs = (((r.get("data") or {}).get("account") or {}).get("organizations")) or []
    if not orgs:
        return None, [], f"組織が取れない: {r.get('errors') or r}"
    for org in orgs:
        r = graphql(token, CHANNELS_QUERY, {"org": org["id"]})
        for ch in (r.get("data") or {}).get("channels") or []:
            if "pinterest" in str(ch.get("service", "")).lower():
                rb = graphql(token, BOARDS_QUERY, {"id": ch["id"]})
                meta = (((rb.get("data") or {}).get("channel") or {}).get("metadata")) or {}
                boards = meta.get("boards") or []
                if not boards:
                    return ch["id"], [], f"ボードが取れない: {rb.get('errors') or rb}"
                return ch["id"], boards, ""
    return None, [], "Buffer に Pinterest のチャンネルが無い"


def pinterest_input(channel_id: str, full: str, image_url: str, alt: str, live: bool,
                    board_id: str, title: str, link: str) -> dict:
    return {
        "channelId": channel_id,
        "text": full,
        "assets": [{"image": {"url": image_url, "metadata": {"altText": alt}}}],
        "schedulingType": "automatic",
        "mode": "shareNow",
        "saveToDraft": not live,
        "source": "omochairo-diagram-probe",
        "aiAssisted": False,
        "metadata": {"pinterest": {"boardServiceId": board_id, "title": title, "url": link}},
    }


def run_pinterest(args, full: str) -> int:
    import notify_buffer as nb
    token = os.environ.get("BUFFER_ACCESS_TOKEN")
    if not token:
        print("BUFFER_ACCESS_TOKEN が要る", file=sys.stderr)
        return 2
    channel_id, boards, why = find_pinterest(token, nb.graphql_request)
    if not channel_id or not boards:
        print(f"[pinterest] {why}", file=sys.stderr)
        return 1
    print("[pinterest] ボード: " + " / ".join(b.get("name", "?") for b in boards))
    board = choose_board(boards, args.board)
    if not board:
        print(f"[pinterest] ボード「{args.board}」が無い", file=sys.stderr)
        return 2
    title = pin_title(args.title, args.text)
    print(f"[pinterest] board={board.get('name')} title={title} url={args.link}")
    variables = {"input": pinterest_input(channel_id, full, args.image_url, args.alt, args.live,
                                          board["serviceId"], title, args.link)}
    result = nb.graphql_request(token, nb.CREATE_POST_MUTATION, variables)
    label = "Pinterest live" if args.live else "Pinterest draft"
    if not nb.report(result, label):
        return 1
    print(f"[{label}] post_id={nb.posted_id(result)}")
    return 0


# ---------------------------------------------------------------- Threads

def run_threads(args, full: str) -> int:
    import notify_threads as nt
    token = os.environ.get("THREADS_ACCESS_TOKEN")
    user_id = os.environ.get("THREADS_USER_ID")
    if not token or not user_id:
        print("THREADS_ACCESS_TOKEN / THREADS_USER_ID が要る", file=sys.stderr)
        return 2
    resp = nt._post(f"{nt.GRAPH_BASE}/{user_id}/threads", {
        "media_type": "IMAGE",
        "image_url": args.image_url,
        "text": full,
        "alt_text": args.alt,
        "access_token": token,
    })
    cid = nt._report("Threads container", resp)
    if not cid:
        return 1
    status = ""
    for _ in range(THREADS_POLL_MAX):
        q = urllib.parse.urlencode({"fields": "status,error_message", "access_token": token})
        try:
            with urllib.request.urlopen(f"{nt.GRAPH_BASE}/{cid}?{q}", timeout=30) as r:
                st = json.loads(r.read().decode("utf-8"))
        except Exception as e:  # noqa: BLE001
            print(f"[Threads status] 取得失敗: {type(e).__name__}", file=sys.stderr)
            st = {}
        status = st.get("status", "")
        print(f"[Threads status] {status} {st.get('error_message') or ''}".rstrip())
        if status in ("FINISHED", "ERROR", "EXPIRED"):
            break
        time.sleep(THREADS_POLL_SECONDS)
    if status != "FINISHED":
        print(f"[Threads] 画像を取り込めなかった (status={status or '不明'})", file=sys.stderr)
        return 1
    if not args.live:
        print("[Threads] 画像の container は FINISHED。publish はしない (未公開の container は 24 時間で消える)")
        return 0
    pub = nt.publish_container(user_id, token, cid)
    tid = nt._report("Threads publish", pub)
    if not tid:
        return 1
    q = urllib.parse.urlencode({"fields": "permalink", "access_token": token})
    try:
        with urllib.request.urlopen(f"{nt.GRAPH_BASE}/{tid}?{q}", timeout=30) as r:
            print(f"[Threads] permalink={json.loads(r.read().decode('utf-8')).get('permalink')}")
    except Exception:  # noqa: BLE001
        pass
    return 0


# ---------------------------------------------------------------- Bluesky

def bluesky_record(full: str, link: str, blob_ref: dict, alt: str, size: tuple[int, int] | None) -> dict:
    image = {"alt": alt, "image": blob_ref}
    if size:
        image["aspectRatio"] = {"width": size[0], "height": size[1]}
    return {
        "$type": "app.bsky.feed.post",
        "text": full,
        "createdAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        "langs": ["ja"],
        "facets": [link_facet(full, link)],
        "embed": {"$type": "app.bsky.embed.images", "images": [image]},
    }


def run_bluesky(args, full: str, blob: bytes, ctype: str) -> int:
    import notify_bluesky as nbs
    identifier = os.environ.get("BLUESKY_IDENTIFIER") or os.environ.get("BLUESKY_HANDLE")
    password = os.environ.get("BLUESKY_APP_PASSWORD")
    pds = os.environ.get("BLUESKY_PDS", nbs.DEFAULT_PDS).rstrip("/")
    if not identifier or not password:
        print("BLUESKY_IDENTIFIER / BLUESKY_APP_PASSWORD が要る", file=sys.stderr)
        return 2
    if len(blob) > BLUESKY_BLOB_MAX:
        print(f"[Bluesky] 画像が {len(blob)} bytes で上限 {BLUESKY_BLOB_MAX} を超える", file=sys.stderr)
        return 1
    sess = nbs.create_session(pds, identifier, password)
    if not nbs._report("createSession", sess):
        return 1
    token, did = sess.get("accessJwt"), sess.get("did")
    up = nbs.upload_blob(pds, token, blob, ctype if ctype.startswith("image/") else "image/jpeg")
    if not nbs._report("uploadBlob", up) or not up.get("blob"):
        return 1
    print("[Bluesky] uploadBlob OK")
    if not args.live:
        print("[Bluesky] 投稿はしない")
        return 0
    record = bluesky_record(full, args.link, up["blob"], args.alt, jpeg_size(blob))
    res = nbs.create_record(pds, token, did, record)
    if not nbs._report("createRecord", res):
        return 1
    uri = res.get("uri", "")
    rkey = uri.rsplit("/", 1)[-1] if uri else ""
    print(f"[Bluesky] uri={uri} url=https://bsky.app/profile/{identifier}/post/{rkey}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--channel", choices=CHANNELS, required=True)
    p.add_argument("--image-url", required=True)
    p.add_argument("--link", required=True)
    p.add_argument("--text", required=True)
    p.add_argument("--alt", required=True)
    p.add_argument("--board", default=None, help="Pinterest のボード名 (無ければ最初のボード)")
    p.add_argument("--title", default=None, help="Pinterest のピンの題 (無ければ本文の 1 行目)")
    p.add_argument("--live", action="store_true", help="本当に 1 本公開する")
    args = p.parse_args(argv)

    for name in ("image_url", "link"):
        if not getattr(args, name).startswith("https://"):
            print(f"--{name.replace('_', '-')} は https:// で始める", file=sys.stderr)
            return 2
    full = build_text(args.text, args.link, args.channel)
    over = check_text(args.channel, full)
    if over:
        print(over, file=sys.stderr)
        return 2
    print(f"--- {args.channel} {'LIVE' if args.live else '公開しない確かめ'} ---\n{full}\n[alt] {args.alt}\n---")

    try:
        blob, ctype = fetch_image(args.image_url)
    except Exception as e:  # noqa: BLE001
        print(f"[image] runner から取れない: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    if not ctype.startswith("image/"):
        print(f"[image] 画像ではない応答: {ctype} (Cloudflare のチャレンジページの疑い)", file=sys.stderr)
        return 1
    if not blob or len(blob) > IMAGE_MAX:
        print(f"[image] 空か大きすぎる: {len(blob)} bytes (上限 {IMAGE_MAX})", file=sys.stderr)
        return 1

    if args.channel == "x":
        return run_x(args, full)
    if args.channel == "threads":
        return run_threads(args, full)
    if args.channel == "pinterest":
        return run_pinterest(args, full)
    return run_bluesky(args, full, blob, ctype)


if __name__ == "__main__":
    sys.exit(main())
