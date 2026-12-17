"""omcha.jp の図解 + 記事リンクを 1 日 1 本、X・Threads・Bluesky・Pinterest に画像付きで投稿する (amazon-navi-brain#140)。

workflow 69 が毎日 1 回回す。候補は omcha.jp の WordPress の公開 API だけで決める
(K8 の待ち行列は使わない):

  1. メディアを "zukai" で探す (slug が `<記事の slug>-zukai` の JPEG。新しい順)
  2. 記事を slug で引き、公開中で、本文にその画像の URL が入っているものだけを候補にする
     (公開保留の図解・差し替え前の古い図解を流さない)
  3. data/diagram_posts.json の posted に無い記事のうち、いちばん新しい図解を 1 本選ぶ。
     季節もの (SEASONS) で時期の外のものは後回し、時期内の行事のものは先に出す (navi-brain#273)

本文は画像の alt から作る (AI は使わない)。リンクには SNS ごとに UTM を付ける。
Pinterest は Buffer 経由で、記事のカテゴリからボードを選ぶ (PIN_BOARDS)。リンクはピンのリンク先に付ける。
投稿の ID は data/diagram_posts.json に書き、61 (fetch_engagement_metrics.py) が反応を測る。

  python scripts/diagram_post.py --dry-run                 # 選んで本文を出すだけ
  python scripts/diagram_post.py --live --state data/diagram_posts.json

exit code: 0 = 1 つ以上の SNS に出せた (dry-run は選べた) / 1 = 全部失敗 / 3 = 候補なし
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

import probe_diagram_post as probe  # noqa: E402  (画像の取得・Buffer/Bluesky の組み立てを共有する)
from _x_text import X_LIMIT, weighted_len  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_STATE = REPO_ROOT / "data" / "diagram_posts.json"
WP_BASE = "https://omcha.jp/wp-json/wp/v2"
MEDIA_PAGES = 5                # 100 件 × 5 ページまで見る
MAX_ARTICLE_LOOKUPS = 15       # 1 回に記事を引く上限 (候補が本文に入っていない場合の読み飛ばし)
SLUG_RE = re.compile(r"^(?P<slug>.+)-zukai(?:-\d+)?$")
CHANNELS = ("x", "threads", "bluesky", "pinterest")
UTM = "utm_source={src}&utm_medium=social&utm_campaign=zukai"
NO_CANDIDATE_EXIT = 3
JST = timezone(timedelta(hours=9))
UA = "omochairo-diagram-post/1.0 (+https://navi.omcha.jp)"

# Pinterest のボード (名前は Pinterest 側と一字一句同じ)。記事のカテゴリ名で選ぶ。
# おでかけ → 育児の悩み (おもちゃのカテゴリが無いとき) → それ以外はおもちゃ、の順。
PIN_BOARD_TOYS = "知育玩具・おもちゃの選び方｜図解"
PIN_BOARD_PARENTING = "子育て・育児の悩み｜図解でわかるヒント"
PIN_BOARD_OUTING = "子連れおでかけ・遊べる施設｜図解"
OUTING_CATEGORIES = {"遊べる施設・旅行"}
PARENTING_CATEGORIES = {"子育て悩みの知恵袋", "育児悩みと解決ヒント", "生活習慣の悩み", "幼児食や食育の悩み",
                        "出産前の悩み", "親子関係の悩み", "心と発達の悩み"}
TOY_CATEGORIES = {"おもちゃ図鑑", "知育玩具・学習系", "キャラクターもの", "おもちゃ知識と選び方", "ブロック・パズル",
                  "人気ジャンル徹底比較", "ボードゲーム", "ぬいぐるみ", "メイキングトイ", "ドール・ドールハウス",
                  "トレカ（トレーディングカード）", "電車/プラレール", "マグネットブロック", "運動遊具（室内外）",
                  "ゲーム機・ゲームソフト", "お絵描き・塗り絵", "乗り物/大型遊具", "メリー・ジム", "赤ちゃん向け (0-1歳)"}


# ---------------------------------------------------------------- 状態

def load_state(path: Path) -> dict:
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    if not isinstance(state, dict):
        state = {}
    if not isinstance(state.get("posted"), dict):
        state["posted"] = {}
    return state


def merge_posted(state: dict, others: list[dict]) -> dict:
    """滞留している書き戻し PR の posted を取り込む (同じ記事を二度出さないため)。"""
    for o in others:
        for k, v in (o.get("posted") or {}).items():
            state["posted"].setdefault(k, v)
    return state


# ---------------------------------------------------------------- 候補

def _get_json(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def list_diagram_media(get=_get_json) -> list[dict]:
    """slug が -zukai で終わる JPEG のメディアを新しい順に返す。"""
    out: list[dict] = []
    for page in range(1, MEDIA_PAGES + 1):
        q = urllib.parse.urlencode({
            "search": "zukai", "per_page": 100, "page": page, "orderby": "date", "order": "desc",
            "_fields": "id,slug,date,alt_text,source_url,mime_type",
        })
        try:
            items = get(f"{WP_BASE}/media?{q}")
        except Exception as e:  # noqa: BLE001  (ページ切れは 400 で返る)
            if page == 1:
                raise
            print(f"[media] page {page} で終わり: {type(e).__name__}")
            break
        if not items:
            break
        for m in items:
            if m.get("mime_type") == "image/jpeg" and SLUG_RE.match(m.get("slug") or ""):
                out.append(m)
        if len(items) < 100:
            break
    return out


def find_article(media: dict, get=_get_json) -> dict | None:
    """図解の記事を返す。公開中で本文にその画像が入っていなければ None。"""
    slug = SLUG_RE.match(media["slug"]).group("slug")
    q = urllib.parse.urlencode({"slug": slug, "_fields": "id,link,status,title,content,categories"})
    posts = get(f"{WP_BASE}/posts?{q}")
    if not posts:
        return None
    p = posts[0]
    if p.get("status") != "publish":
        return None
    src = media.get("source_url") or ""
    stem = src.rsplit(".", 1)[0]   # 縮小版 (-768x1024.jpg など) でも入っていればよい
    if not stem or stem not in ((p.get("content") or {}).get("rendered") or ""):
        return None
    return p


# 季節もの (navi-brain#273)。図解の slug と alt に語があれば、その時期の外では後回しにする。
# 時期は (開始 月-日, 終了 月-日)。Pinterest は前もって探されるので、開始を 1〜2 か月早めにとる。
# 行事 (ハロウィン以下) に当たる記事は行事の時期だけで決める (「冬のクリスマス」が 12-25 以降も冬で通らないように)。
# 夏・冬の両方に当たる記事 (例: 「冬も水遊び」) は、どちらかが時期内なら出す。
GENERAL_SEASONS = {"夏", "冬"}
SEASONS: tuple[tuple[str, tuple[int, int], tuple[int, int], re.Pattern], ...] = (
    ("夏", (4, 1), (8, 31), re.compile(
        r"夏|浮き輪|ラッシュガード|水着|(?<!ボール)プール|水遊び|噴水|氷のう|涼し|熱中症|日焼け|虫よけ|花火|かき氷|扇風機"
        r"|ukiwa|rashguard|hyounou|funsui")),
    ("冬", (10, 15), (2, 29), re.compile(r"冬|雪遊び|雪だるま|(?<![ァ-ヴー])スキー|こたつ")),
    ("ハロウィン", (9, 1), (10, 31), re.compile(r"ハロウィン|halloween", re.I)),
    ("クリスマス", (10, 1), (12, 24), re.compile(r"クリスマス|アドベント|サンタ|christmas|advent(?!ure)", re.I)),
    ("お正月", (12, 1), (1, 15), re.compile(r"お正月|お年玉|福袋|初売り|otoshidama|fukubukuro")),
    ("節分", (1, 5), (2, 3), re.compile(r"節分|豆まき|setsubun")),
    ("ひな祭り", (1, 15), (3, 3), re.compile(r"ひな祭り|ひなまつり|雛|hinamatsuri")),
    ("こどもの日", (3, 15), (5, 5), re.compile(r"こどもの日|五月人形|鯉のぼり|こいのぼり")),
    ("入園・入学", (1, 1), (4, 15), re.compile(r"入園(?:準備|グッズ|式|祝い)|入学")),
)


def _in_window(day, start: tuple[int, int], end: tuple[int, int]) -> bool:
    md = (day.month, day.day)
    if start <= end:
        return start <= md <= end
    return md >= start or md <= end   # 年をまたぐ時期 (12-01〜01-15 など)


def off_season(media: dict, day) -> str | None:
    """季節ものの図解で、どの時期にも当たらなければその季節名 (例 "夏") を返す。季節ものでなければ None。"""
    text = f"{media.get('slug') or ''} {media.get('alt_text') or ''}"
    hits = [(name, s, e) for name, s, e, pat in SEASONS if pat.search(text)]
    events = [h for h in hits if h[0] not in GENERAL_SEASONS]
    hits = events or hits
    if not hits or any(_in_window(day, s, e) for _, s, e in hits):
        return None
    return "・".join(name for name, _, _ in hits)


def _days_left(day, end: tuple[int, int]) -> int:
    """day から時期の終わり (月-日) までの日数。年またぎは翌年の日付で数える。"""
    from datetime import date
    m, d = end
    if (m, d) == (2, 29):
        m, d = (2, 28)   # 平年に無い日。1 日の差は順番にしか効かない
    last = date(day.year, m, d)
    if last < day:
        last = date(day.year + 1, m, d)
    return (last - day).days


def timely_event(media: dict, day) -> tuple[str, int] | None:
    """時期内の行事 (クリスマス・お正月など。夏・冬は除く) の図解なら (行事名, 終わりまでの日数) を返す。"""
    text = f"{media.get('slug') or ''} {media.get('alt_text') or ''}"
    live = [(name, _days_left(day, e)) for name, s, e, pat in SEASONS
            if name not in GENERAL_SEASONS and pat.search(text) and _in_window(day, s, e)]
    return min(live, key=lambda x: x[1]) if live else None


def pick(state: dict, get=_get_json, today=None) -> tuple[dict, dict] | None:
    """まだ出していない図解を 1 本選ぶ。順番は (1) 時期内の行事の図解 (時期の終わりが近い順)、
    (2) 新しい順、(3) 季節外れの図解 (後回し)。"""
    posted = state["posted"]
    today = today or datetime.now(JST).date()
    seen: set[str] = set()
    deferred: list[dict] = []
    fresh: list[dict] = []
    timely: list[tuple[int, dict]] = []
    for m in list_diagram_media(get):
        slug = SLUG_RE.match(m["slug"]).group("slug")
        if slug in seen:
            continue
        seen.add(slug)
        if any(rec.get("slug") == slug for rec in posted.values()):
            continue
        season = off_season(m, today)
        if season:
            print(f"[pick] 後回し {slug}: 季節外れ ({season})")
            deferred.append(m)
            continue
        event = timely_event(m, today)
        if event:
            print(f"[pick] 先に出す {slug}: 時期内 ({event[0]}・あと {event[1]} 日)")
            timely.append((event[1], m))
        else:
            fresh.append(m)
    timely_first = [m for _, m in sorted(timely, key=lambda x: x[0])]   # 同じ日数なら新しい順のまま
    for group in (timely_first, fresh, deferred):   # 記事を引く上限は組ごと (時期内の読み飛ばしで後回しの組が見られなくならないように)
        lookups = 0
        for m in group:
            if lookups >= MAX_ARTICLE_LOOKUPS:
                break
            lookups += 1
            art = find_article(m, get)
            if art and str(art["id"]) not in posted:
                return m, art
            print(f"[pick] skip {SLUG_RE.match(m['slug']).group('slug')}: 公開中の記事の本文に図解が無い")
    return None


# ---------------------------------------------------------------- 本文

def _html_unescape(s: str) -> str:
    import html
    return html.unescape(re.sub(r"<[^>]+>", "", s or "")).strip()


def compose(alt: str, title: str) -> tuple[str, str]:
    """(見出し, 説明) を alt から作る。alt の形は「<見出し>の図解。<A>・<B>・<C>を1枚にまとめた」。"""
    alt = (alt or "").strip()
    if "の図解。" in alt:
        head, rest = alt.split("の図解。", 1)
        rest = rest.strip().rstrip("。")
        if rest.endswith("を1枚にまとめた"):
            rest = rest[: -len("を1枚にまとめた")] + "を1枚の図解にまとめました。"
        elif rest:
            rest += "。"
        return head.strip(), rest
    return _html_unescape(title), "1枚の図解にまとめました。"


def category_names(ids: list[int], get=None) -> list[str] | None:
    """カテゴリ名を返す。取れなければ None (違うボードに出さないよう、その日の Pinterest は飛ばす)。"""
    if not ids:
        return []
    get = get or _get_json
    q = urllib.parse.urlencode({"include": ",".join(str(i) for i in ids), "per_page": 100, "_fields": "id,name"})
    try:
        return [_html_unescape(c.get("name", "")) for c in get(f"{WP_BASE}/categories?{q}")]
    except Exception as e:  # noqa: BLE001
        print(f"[Pinterest] カテゴリが取れない: {type(e).__name__}", file=sys.stderr)
        return None


def board_for(categories: list[str]) -> str:
    cats = set(categories)
    if cats & OUTING_CATEGORIES:
        return PIN_BOARD_OUTING
    if cats & PARENTING_CATEGORIES and not cats & TOY_CATEGORIES:
        return PIN_BOARD_PARENTING
    return PIN_BOARD_TOYS


PIN_BOARD_PHRASES = {
    PIN_BOARD_TOYS: "年齢別の知育玩具・おもちゃ選びや、プレゼント選びの参考に。",
    PIN_BOARD_PARENTING: "子育て・育児の悩みを解決するヒントに。",
    PIN_BOARD_OUTING: "子連れのおでかけ・遊び場選びの参考に。",
}
PIN_SITE_LINE = "くわしくは記事で（おもちゃいろ）"


def pin_description(head: str, rest: str, board: str) -> str:
    """ピンの説明。図解の要点 + ボードごとの探される語 (リンクはピンのリンク先に付く)。"""
    h = head if head.endswith(("。", "！", "？", "!", "?")) else f"{head}。"
    lead = f"{h}{rest}"
    parts = [lead, PIN_BOARD_PHRASES.get(board, ""), PIN_SITE_LINE]
    text = "\n\n".join(p for p in parts if p)
    return text[: probe.PINTEREST_TEXT_LIMIT]


def link_for(article_link: str, channel: str, variant: str | None = None) -> str:
    sep = "&" if "?" in article_link else "?"
    link = f"{article_link}{sep}{UTM.format(src=channel)}"
    return f"{link}&utm_content={variant}" if variant else link


# 文面の書き方 (navi-brain#273)。日ごとに入れ替えて、#140 の反応と GA4 の utm_content で比べる。
#   head        : 「📌 図解の見出し + 要点 + リンク」(12-09 までの形)
#   title       : 記事タイトル (何歳から？・比較 など読み手の疑問の形が多い) を書き出しに
#   title_reply : title と同じ本文でリンクを外し、リンクは自分の返信に付ける (Threads だけ)
TEXT_VARIANTS = ("head", "title")
THREADS_VARIANTS = ("head", "title", "title_reply")
THREADS_REPLY_TEXT = "図解の元の記事はこちら👇\n{link}"


def variant_for(channel: str, day) -> str:
    """その日の書き方。日付の通し番号で回す (同じ日は再実行しても同じ書き方)。"""
    cycle = THREADS_VARIANTS if channel == "threads" else TEXT_VARIANTS
    return cycle[day.toordinal() % len(cycle)]


def compose_variant(channel: str, variant: str, head: str, rest: str, title: str,
                    article_link: str) -> tuple[str, str | None]:
    """(本文, 返信の本文 or None) を返す。"""
    link = link_for(article_link, channel, variant)
    if variant == "head":
        return build_post(channel, head, rest, link), None
    if variant == "title_reply":
        # 本文はリンク無しで上限に収める。build_post はリンクを足すので、空のリンクで組んで末尾を外す
        body = build_post(channel, title, rest, "", mark="").rstrip()
        return body, THREADS_REPLY_TEXT.format(link=link)
    return build_post(channel, title, rest, link, mark=""), None


def _fits(channel: str, full: str) -> bool:
    if channel == "x":
        return weighted_len(full) <= X_LIMIT - 5
    if channel == "bluesky":
        return len(full) <= probe.BLUESKY_TEXT_LIMIT
    if channel == "pinterest":
        return len(full) <= probe.PINTEREST_TEXT_LIMIT
    return len(full) <= probe.THREADS_TEXT_LIMIT


def build_post(channel: str, head: str, rest: str, link: str, mark: str = "📌 ") -> str:
    """上限に収まるように、説明 → 見出しの順に削る。リンクは必ず残す (Pinterest はリンク先に付ける)。"""
    for text in (f"{mark}{head}\n\n{rest}" if rest else f"{mark}{head}", f"{mark}{head}"):
        full = probe.build_text(text, link, channel)
        if _fits(channel, full):
            return full
    h = head
    while h and not _fits(channel, probe.build_text(f"{mark}{h}…", link, channel)):
        h = h[:-1]
    return probe.build_text(f"{mark}{h}…", link, channel)


# ---------------------------------------------------------------- 投稿

def post_x(full: str, image_url: str, alt: str) -> str | None:
    import notify_buffer as nb
    token, channel_id = os.environ.get("BUFFER_ACCESS_TOKEN"), os.environ.get("BUFFER_X_CHANNEL_ID")
    if not token or not channel_id:
        print("[X] BUFFER_ACCESS_TOKEN / BUFFER_X_CHANNEL_ID が無い", file=sys.stderr)
        return None
    res = nb.graphql_request(token, nb.CREATE_POST_MUTATION,
                             {"input": probe.buffer_input(channel_id, full, image_url, alt, live=True)})
    return nb.posted_id(res) if nb.report(res, "X") else None


def post_pinterest(full: str, image_url: str, alt: str, title: str, link: str, board_name: str) -> str | None:
    import notify_buffer as nb
    token = os.environ.get("BUFFER_ACCESS_TOKEN")
    if not token:
        print("[Pinterest] BUFFER_ACCESS_TOKEN が無い", file=sys.stderr)
        return None
    channel_id, boards, why = probe.find_pinterest(token, nb.graphql_request)
    if not channel_id or not boards:
        print(f"[Pinterest] {why}", file=sys.stderr)
        return None
    board = probe.choose_board(boards, board_name)
    if not board:
        # Buffer はボードの一覧を覚えていて、Pinterest で増やしても自動では読み直さない
        # (Buffer の作成画面の「Refresh boards」で読み直す)
        print(f"[Pinterest] Buffer にボード「{board_name}」が見えない", file=sys.stderr)
        return None
    res = nb.graphql_request(token, nb.CREATE_POST_MUTATION, {"input": probe.pinterest_input(
        channel_id, full, image_url, alt, True, board["serviceId"], probe.pin_title(title, full), link)})
    return nb.posted_id(res) if nb.report(res, "Pinterest") else None


def post_threads(full: str, image_url: str, alt: str, reply_text: str | None = None) -> dict | None:
    """{"post_id", "reply_id"} を返す。返信だけ失敗したときは本文の投稿を成功として返す
    (本文は公開済みなので、失敗にするとやり直しで二重に出る)。"""
    import notify_threads as nt
    pid = _post_threads_image(full, image_url, alt)
    if not pid:
        return None
    out = {"post_id": pid, "reply_id": None}
    if reply_text:
        token, user_id = os.environ.get("THREADS_ACCESS_TOKEN"), os.environ.get("THREADS_USER_ID")
        try:  # 例外 (timeout など) でも本文の post_id は返す。失うと翌日に二重に出る
            rcid = nt._report("Threads reply container",
                              nt.create_container(user_id, token, reply_text, reply_to_id=pid))
            if rcid:
                out["reply_id"] = nt._report("Threads reply publish", nt.publish_container(user_id, token, rcid))
        except Exception as e:  # noqa: BLE001  (中身は token を含みうるので型名だけ)
            print(f"[Threads reply] 例外: {type(e).__name__}", file=sys.stderr)
        if not out["reply_id"]:
            print(f"::warning::[Threads] 本文は公開済み (id={pid}) だがリンクの返信に失敗", file=sys.stderr)
    return out


def _post_threads_image(full: str, image_url: str, alt: str) -> str | None:
    import notify_threads as nt
    token, user_id = os.environ.get("THREADS_ACCESS_TOKEN"), os.environ.get("THREADS_USER_ID")
    if not token or not user_id:
        print("[Threads] THREADS_ACCESS_TOKEN / THREADS_USER_ID が無い", file=sys.stderr)
        return None
    cid = nt._report("Threads container", nt._post(f"{nt.GRAPH_BASE}/{user_id}/threads", {
        "media_type": "IMAGE", "image_url": image_url, "text": full, "alt_text": alt, "access_token": token,
    }))
    if not cid:
        return None
    for _ in range(probe.THREADS_POLL_MAX):
        q = urllib.parse.urlencode({"fields": "status", "access_token": token})
        try:
            with urllib.request.urlopen(f"{nt.GRAPH_BASE}/{cid}?{q}", timeout=30) as r:
                status = json.loads(r.read().decode("utf-8")).get("status", "")
        except Exception:  # noqa: BLE001  (URL に token が入るので中身は出さない)
            status = ""
        if status in ("FINISHED", "ERROR", "EXPIRED"):
            break
        time.sleep(probe.THREADS_POLL_SECONDS)
    if status != "FINISHED":
        print(f"[Threads] 画像を取り込めなかった (status={status or '不明'})", file=sys.stderr)
        return None
    return nt._report("Threads publish", nt.publish_container(user_id, token, cid))


def post_bluesky(full: str, link: str, blob: bytes, ctype: str, alt: str) -> str | None:
    import notify_bluesky as nbs
    ident = os.environ.get("BLUESKY_IDENTIFIER") or os.environ.get("BLUESKY_HANDLE")
    pw = os.environ.get("BLUESKY_APP_PASSWORD")
    pds = os.environ.get("BLUESKY_PDS", nbs.DEFAULT_PDS).rstrip("/")
    if not ident or not pw:
        print("[Bluesky] BLUESKY_IDENTIFIER / BLUESKY_APP_PASSWORD が無い", file=sys.stderr)
        return None
    if len(blob) > probe.BLUESKY_BLOB_MAX:
        print(f"[Bluesky] 画像が {len(blob)} bytes で上限超え", file=sys.stderr)
        return None
    sess = nbs.create_session(pds, ident, pw)
    if not nbs._report("createSession", sess):
        return None
    up = nbs.upload_blob(pds, sess.get("accessJwt"), blob, ctype if ctype.startswith("image/") else "image/jpeg")
    if not nbs._report("uploadBlob", up) or not up.get("blob"):
        return None
    rec = probe.bluesky_record(full, link, up["blob"], alt, probe.jpeg_size(blob))
    res = nbs.create_record(pds, sess.get("accessJwt"), sess.get("did"), rec)
    if not nbs._report("createRecord", res):
        return None
    print(f"[Bluesky] OK uri={res.get('uri')}")
    return res.get("uri")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="選んで本文を出すだけ")
    mode.add_argument("--live", action="store_true", help="本当に投稿して state に書く")
    ap.add_argument("--state", type=Path, default=DEFAULT_STATE)
    ap.add_argument("--absorb", type=Path, action="append", default=[],
                    help="滞留している書き戻し PR の diagram_posts.json (posted を取り込む)")
    ap.add_argument("--channels", default=",".join(CHANNELS))
    args = ap.parse_args(argv)
    channels = [c for c in args.channels.split(",") if c]
    if not channels or any(c not in CHANNELS for c in channels):
        print(f"--channels は {CHANNELS} から選ぶ", file=sys.stderr)
        return 2

    state = merge_posted(load_state(args.state), [load_state(p) for p in args.absorb])
    chosen = pick(state)
    if not chosen:
        print("[pick] 候補なし (新しい図解が公開されるまで待つ)")
        if args.live and args.absorb:
            args.state.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return NO_CANDIDATE_EXIT
    media, art = chosen
    alt = (media.get("alt_text") or "").strip() or _html_unescape(art["title"]["rendered"])
    head, rest = compose(alt, art["title"]["rendered"])
    image_url = media["source_url"]
    board = ""
    if "pinterest" in channels:
        names = category_names(art.get("categories") or [])
        board = board_for(names) if names is not None else ""
    # Pinterest は検索で見つけてもらう場所なので、題は検索語の入った記事タイトル、
    # 説明は図解の要点 + ボードごとの探される語にする (navi-brain#273)
    article_title = _html_unescape(art["title"]["rendered"])
    pin_title = probe.pin_title(article_title, head)
    today = datetime.now(JST).date()
    variants = {c: variant_for(c, today) for c in channels if c != "pinterest"}
    posts: dict[str, str] = {}
    replies: dict[str, str | None] = {}
    for c in channels:
        if c == "pinterest":
            posts[c] = pin_description(head, rest, board)
        else:
            posts[c], replies[c] = compose_variant(c, variants[c], head, rest, article_title, art["link"])
    print(f"[pick] post_id={art['id']} slug={media['slug']} image={image_url}")
    for c, full in posts.items():
        print(f"--- {c}{' (' + variants[c] + ')' if c in variants else ''} ---\n{full}")
        if replies.get(c):
            print(f"[返信] {replies[c]}")
    if board:
        print(f"[Pinterest] board={board} title={pin_title}")
    if args.dry_run:
        return 0

    try:
        blob, ctype = probe.fetch_image(image_url)
    except Exception as e:  # noqa: BLE001
        print(f"[image] 取れない: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    if not ctype.startswith("image/") or not blob or len(blob) > probe.IMAGE_MAX:
        print(f"[image] 使えない応答: type={ctype} size={len(blob)}", file=sys.stderr)
        return 1

    def _safe(label, fn, *a):
        # 1 つの SNS の例外 (timeout など) で落ちると、先に出せた SNS の記録が残らず翌日に
        # 二重投稿になる。例外はその SNS の失敗として扱う (中身は token を含みうるので型名だけ)。
        try:
            return fn(*a)
        except Exception as e:  # noqa: BLE001
            print(f"[{label}] 例外で失敗: {type(e).__name__}", file=sys.stderr)
            return None

    # 失敗した SNS は null で記録し、やり直さない (記事単位で 1 回だけ出す。成功した SNS への再投稿を防ぐ)。
    result: dict[str, dict | None] = {}
    if "x" in posts:
        pid = _safe("X", post_x, posts["x"], image_url, alt)
        result["x"] = {"post_id": pid, "text": posts["x"], "variant": variants["x"]} if pid else None
    if "threads" in posts:
        th = _safe("Threads", post_threads, posts["threads"], image_url, alt, replies.get("threads"))
        result["threads"] = ({"post_id": th["post_id"], "text": posts["threads"], "variant": variants["threads"],
                              **({"reply_id": th["reply_id"]} if replies.get("threads") else {})}
                             if th else None)
    # 試し投稿 (68) で Pinterest にだけ先に出した記事は、Pinterest だけ飛ばして記録を引き継ぐ
    pinned = (state.get("pinterest_already") or {}).get(str(art["id"]))
    if "pinterest" in posts and isinstance(pinned, dict):
        print("[Pinterest] 試し投稿で出し済みなので飛ばす")
        result["pinterest"] = pinned
    elif "pinterest" in posts and not board:
        print("[Pinterest] ボードを決められないので飛ばす", file=sys.stderr)
        result["pinterest"] = None
    elif "pinterest" in posts:
        pid = _safe("Pinterest", post_pinterest, posts["pinterest"], image_url, alt, pin_title,
                    link_for(art["link"], "pinterest"), board)
        result["pinterest"] = {"post_id": pid, "board": board, "title": pin_title} if pid else None
    if "bluesky" in posts:
        uri = _safe("Bluesky", post_bluesky, posts["bluesky"], link_for(art["link"], "bluesky", variants["bluesky"]),
                    blob, ctype, alt)
        result["bluesky"] = {"uri": uri, "text": posts["bluesky"], "variant": variants["bluesky"]} if uri else None

    if not any(v for c, v in result.items() if not (c == "pinterest" and isinstance(pinned, dict))):
        print("[post] 全部の SNS で失敗。state は書かない (次回に同じ図解をやり直す)", file=sys.stderr)
        if args.absorb:
            args.state.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return 1
    state["posted"][str(art["id"])] = {
        "slug": SLUG_RE.match(media["slug"]).group("slug"),
        "media_id": media["id"],
        "image": image_url,
        "published_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        **result,
    }
    args.state.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    ok = [c for c, v in result.items() if v]
    print(f"[post] 出せた: {', '.join(ok)} / 失敗: {', '.join(c for c, v in result.items() if not v) or 'なし'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
