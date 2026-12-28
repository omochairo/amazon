"""source_status.py — 商品ごとの出典の状態を覚える (候補供給 P1b, 仕様 navi-candidate-supply §4.1〜4.3)。

記事レーンの事前チェック (出典を開いて、要るサイト数に届くか) の結果を ASIN ごとに 1 行持つ。
出典の無い商品は待っても探しても出てこない (2026-11-22 の計測: 外した 113 件のうち後で書けたのは 0)。
3 日ごとに同じ商品を開き直すのをやめ、きっかけがあるときだけ見直す。

状態:
- writable      届いた。合格の URL は持たない (書く直前に必ず取り直す)
- insufficient  届かなかった。90 日後か、新しい候補 URL が増えたら見直す
- waiting_new   新発売で届かなかった。初観測から 14・30・60 日目に見直し、60 日を過ぎたら insufficient
- article_short 記事はあるが、今の判定で引用できる出典が要るサイト数に届かない (2026-11-23 の点検)。
                見直して届いたら書き直しの待ちに入れる (writable_article に変える)
- written       記事レーンが記事を書いた (PR を出した)。行を消すとリポジトリの写しとの合わせで前の状態が
                戻るので、消さずにこの状態にする
- writable_article  article_short が届いた。書き直しの待ちに入れた (記事の点検では見直さない。
                順番が来たら記事レーンが書き、記事ができたら行を消す)

体験談素材の待ち (#4841 B。状態とは別の項目で持ち、事前チェックで行を書き直しても引き継ぐ):
- material_requested     出典は届いたが体験談素材 (per_asin/<ASIN>/experience.json) が無いので、
                         書くのを 1 回だけ見送った日。マイニング (mine_experience) はこの印の商品を先に掘る
- material_wait_until    この日まで待つ。過ぎたら素材が無くても書く (2 回は待たない)
- material_pool / material_source_keyword  見送ったときの候補の出自 (戻って書くときの出自台帳用)

行が無い = 未検査。書き手は K8 の記事レーンだけ。実行中は state_dir/source_status.json が正で、
回の終わりに data/source_status.json として出自台帳と同じ PR に入れる (Actions 側の参照用)。
"""
from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path

FILE_NAME = "source_status.json"
REPO_PATH = "data/source_status.json"
RECHECK_DAYS = 90
ARTICLE_RECHECK_DAYS = 30
NEW_RECHECK_DAYS = (14, 30, 60)
WAIT_STATES = ("insufficient", "waiting_new", "article_short")
# 体験談素材の待ち (#4841 B)。record が行を作り直しても引き継ぐ項目
MATERIAL_KEYS = ("material_requested", "material_wait_until", "material_pool",
                 "material_source_keyword", "material_ahead")
# 素材の待ちを数える状態 (出典が届いていて、書ける)。後の事前チェックで出典が足りなくなった
# 商品は、出典の状態の待ちに従う (先頭に戻さない・マイニングにも頼まない)
MATERIAL_STATES = ("writable", "writable_article")


def load(path) -> dict:
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def save(path, status: dict) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(dict(sorted(status.items())), ensure_ascii=False, indent=1) + "\n",
                   encoding="utf-8")
    os.replace(tmp, p)


def merge(base: dict, ours: dict) -> dict:
    """ASIN ごとに checked_at が新しい方を採る (同じなら ours)。"""
    out = dict(base)
    for a, e in ours.items():
        b = out.get(a)
        if not isinstance(b, dict) or (e.get("checked_at") or "") >= (b.get("checked_at") or ""):
            out[a] = e
    return out


def _date(s):
    try:
        return dt.date.fromisoformat((s or "")[:10])
    except ValueError:
        return None


GIT_FIRST_SEEN_LIMIT = 30   # 1 回の実行で git log を呼ぶ上限 (K8 の実測: 1 回 0.5〜2 秒)
GIT_TIMEOUT = 20
_git_calls = 0
_shallow: dict = {}


def _is_shallow(cwd) -> bool:
    import subprocess
    key = str(cwd)
    if key not in _shallow:
        try:
            r = subprocess.run(["git", "rev-parse", "--is-shallow-repository"], cwd=cwd,
                               capture_output=True, text=True, timeout=GIT_TIMEOUT)
            _shallow[key] = r.returncode != 0 or r.stdout.strip() != "false"
        except (OSError, subprocess.SubprocessError):
            _shallow[key] = True
    return _shallow[key]


def git_first_seen(asin: str, cwd=None, rel: str = "data/raw/per_asin") -> str | None:
    """`per_asin/<ASIN>/amazon.json` が初めて入ったコミットの日 (git log)。

    浅い clone では履歴が途中で切れて新しい日付が出るので使わない。1 回の実行で
    GIT_FIRST_SEEN_LIMIT 回まで (上限に達したら None で、次の回に持ち越す)。
    """
    global _git_calls
    import subprocess
    cwd = cwd or "."
    if _git_calls >= GIT_FIRST_SEEN_LIMIT or _is_shallow(cwd):
        return None
    _git_calls += 1
    try:
        r = subprocess.run(["git", "log", "--diff-filter=A", "--format=%as", "--",
                            f"{rel}/{asin}/amazon.json"], cwd=cwd, capture_output=True,
                           text=True, timeout=GIT_TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    days = [d for d in r.stdout.split() if _date(d)]
    return min(days) if days else None  # 追加が複数回 (消えて戻った) なら一番古い日


def first_seen(asin: str, history_dir: str = "data/price_watch/history", cached=None,
               use_git: bool = True, git_cwd=None) -> str | None:
    """初観測日。状態を書いた日では代用しない (古い商品が新しく見える)。

    順に: 状態に持っている正確な値 (近似でないもの) → price_watch の最古の観測 →
    git log で商品データが初めて入った日 (1 回だけ計算して状態に持つ)。無ければ None。
    """
    if isinstance(cached, dict) and cached.get("first_seen") and not cached.get("first_seen_approx"):
        return cached["first_seen"]
    try:
        with open(os.path.join(history_dir, f"{asin}.jsonl"), encoding="utf-8") as f:
            for line in f:
                try:
                    ts = json.loads(line).get("ts")
                except ValueError:
                    continue
                if ts:
                    return ts[:10]
    except FileNotFoundError:
        pass
    return git_first_seen(asin, git_cwd) if use_git else None


def _new_recheck(first: str | None, today: dt.date):
    """新発売の次の見直し日。60 日を過ぎていれば None (insufficient にする)。"""
    f = _date(first) or today
    for d in NEW_RECHECK_DAYS:
        day = f + dt.timedelta(days=d)
        if day > today:
            return day
    return None


def record(status: dict, asin: str, *, sites: int, need: int, checked_urls, today: dt.date,
           new_product: bool, has_article: bool = False, first: str | None = None) -> dict:
    """事前チェックの結果を 1 行に書く。戻り値はその行。"""
    prev = status.get(asin) if isinstance(status.get(asin), dict) else {}
    ok = sites >= need
    e = {
        "sites": int(sites), "need": int(need), "checked_at": today.isoformat(),
        "checked_urls": sorted(set(checked_urls)), "checks": int(prev.get("checks") or 0) + 1,
    }
    # 近似 (最初に調べた日) は、正確な日 (first) が分かったら置き換える
    fs = first if (first and prev.get("first_seen_approx")) else (prev.get("first_seen") or first)
    if not fs and new_product:
        # 初観測 (price_watch) が無い新発売は、最初に調べた日を起点にする。毎回の今日を起点にすると
        # 見直し日が 14 日先に延び続けて 60 日に届かない。古い商品は新発売にならない (ASIN で判定) ので
        # 「古い商品が新しく見える」心配は無い
        fs = today.isoformat()
        e["first_seen_approx"] = True
    elif prev.get("first_seen_approx") and fs == prev.get("first_seen") and fs != first:
        e["first_seen_approx"] = True
    if fs:
        e["first_seen"] = fs
    for k in MATERIAL_KEYS:
        if k in prev:
            e[k] = prev[k]
    if has_article:
        e["state"] = "writable_article" if ok else "article_short"
        if not ok:
            e["recheck_after"] = (today + dt.timedelta(days=ARTICLE_RECHECK_DAYS)).isoformat()
    elif ok:
        e["state"] = "writable"
    elif new_product and (nxt := _new_recheck(fs, today)):
        e["state"] = "waiting_new"
        e["recheck_after"] = nxt.isoformat()
    else:
        e["state"] = "insufficient"
        e["recheck_after"] = (today + dt.timedelta(days=RECHECK_DAYS)).isoformat()
    status[asin] = e
    return e


def material_waiting(entry, today: dt.date) -> bool:
    """体験談素材の待ちの最中か (material_wait_until がまだ来ていない)。"""
    if not isinstance(entry, dict) or not entry.get("material_requested"):
        return False
    until = _date(entry.get("material_wait_until"))
    return until is not None and today < until


def request_material(entry: dict, today: dt.date, days: int, pool: str = "",
                     source_keyword=None, ahead: bool = False) -> dict:
    """書くのを見送り、マイニングに素材を頼む印を付ける (#4841 B)。1 商品 1 回だけ。

    ahead: 書く順番が来る前に在庫の素材を頼んでおく印 (navi-brain#287)。急いで書く理由は無いので、
    素材が届いても・待ちが明けても先頭には戻さない (在庫の候補の中で先に並ぶだけ)。
    """
    entry["material_requested"] = today.isoformat()
    entry["material_wait_until"] = (today + dt.timedelta(days=int(days))).isoformat()
    entry["material_pool"] = pool or ""
    entry["material_source_keyword"] = source_keyword
    if ahead:
        entry["material_ahead"] = True
    return entry


def material_ready(status: dict, today: dt.date) -> list[str]:
    """素材の待ちが明けて、まだ書いていない ASIN (待ちが明けた順)。記事レーンが候補の先頭に戻す。"""
    out = []
    for asin, e in (status or {}).items():
        if (not isinstance(e, dict) or not e.get("material_requested")
                or e.get("material_ahead")
                or e.get("state") not in MATERIAL_STATES or material_waiting(e, today)):
            continue
        out.append((e.get("material_wait_until") or "", asin))
    return [a for _, a in sorted(out)]


def material_requested_asins(status: dict) -> list[str]:
    """素材を頼まれていて、まだ書いていない ASIN (待ちの期限が近い順。先に頼んだ在庫は後ろ)。マイニングが先に掘る。"""
    out = []
    for asin, e in (status or {}).items():
        if (isinstance(e, dict) and e.get("material_requested")
                and e.get("state") in MATERIAL_STATES):
            out.append((bool(e.get("material_ahead")), e.get("material_wait_until") or "", asin))
    return [a for *_, a in sorted(out)]


def waiting_asins(status: dict, today: dt.date) -> set[str]:
    """出典の状態が待ちで、見直しの期限 (recheck_after) がまだ来ていない ASIN。

    新しい候補 URL が増えたか (due の new_urls) は見ない (候補を組むのが重いので、
    書き直しの待ちの数を数える側の近似。増えていれば次の記事レーンの回で状態が変わる)。
    書き直しの待ちの上限 (rewrite_queue.backlog_asins) と、型違いの書き直しを積む量
    (writer_lane.series_rewrite_picks) が、今は消化されない印を数えないために使う (navi-brain#211)。
    """
    out = set()
    for asin, e in (status or {}).items():
        if not isinstance(e, dict) or e.get("state") not in WAIT_STATES:
            continue
        ra = _date(e.get("recheck_after"))
        if ra is not None and today < ra:
            out.add(asin)
    return out


def due(entry, current_urls, today: dt.date) -> tuple[bool, str]:
    """見直す (事前チェックで本文を開く) か。(見直すか, 理由)。

    見直すのは: 行が無い・writable・期限が来た・今の候補 URL に前回開いていない URL がある
    (増えたときだけ。リンク切れで減っただけでは見直さない)。
    """
    if not isinstance(entry, dict) or not entry.get("state"):
        return True, "unchecked"
    state = entry["state"]
    if state == "writable":
        return True, "writable"
    if state == "writable_article":
        # 書き直しの待ちに入れた。順番が来たら書く (記事の点検 recheck_articles は article_short だけを見る)
        return True, "rewrite_queued"
    if state not in WAIT_STATES:
        return True, "unknown_state"
    new = set(current_urls) - set(entry.get("checked_urls") or ())
    if new:
        return True, "new_urls"
    ra = _date(entry.get("recheck_after"))
    if ra is None or today >= ra:
        return True, "recheck_due"
    return False, state
