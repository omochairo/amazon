"""エンゲージ投稿の反応を書き手に返す (navi-brain#279 R4)。

amazon の workflow 61 が private の amazon-navi-brain#140 に残す反応 (`<!-- engagement-metrics-json -->`) を
K8 の engagement_lane.py が読み、次の下書きのプロンプトに次の 3 つを足す。

  - 型 (daily の subcategory) ごとの直近 6 週の反応
  - 型ごとの本数の目安。反応の良い型に寄せるが、どの型も最低 1 本は残して試し続ける
  - 反応が多かった投稿と、表示されたのに反応が無かった投稿の本文の例

目的は SNS から記事に来る人を増やすことで、リンク無し投稿はフォロワーと届く範囲を広げるための手段。
反応 (いいね・返信) を物差しにするのは、フォロワーが増えるかを投稿ごとには測れないため [推]。

チャネルの対応: レーンの "threads" は Threads の行、"x" は Bluesky の行で見る (X の定時投稿は
2026-12-09 に止め、X のキューは Bluesky に流している)。

🚨 値と本文は private。ここで作ったものはプロンプト (K8 の state-dir) にだけ入れる。PR・標準出力・
   台帳には出さない。

#140 の読み込みは 1 日 1 回 (state-dir にキャッシュ)。読めなくてもレーンは止めない (手がかり無しで書く)。
runner と同じく Python 3.8 で import できる書き方にしている。
"""
from __future__ import annotations

import datetime as dt
import json
import re
import statistics
from pathlib import Path

METRICS_REPO = "omochairo/amazon-navi-brain"
METRICS_ISSUE = 140
CACHE_NAME = "engagement_feedback.json"
CACHE_TTL_H = 20
MAX_PAGES = 30
WEEKS = 6               # 4 週では型ごとに 10 本に届かない (12-18 の実データ: 6〜20 本)
DAY = 3                 # 全投稿にある 3 日後の値で比べる
MIN_N = 8               # 型ごとにこれ未満なら本数の目安を出さない (偏った少数で寄せない)
FLOOR = 1               # どの型も最低この本数は残す (試し続ける)
EXAMPLES = 3
SUBS = ("observation", "vent", "anecdote", "worry", "light_question")
LANE_TO_METRICS = {"threads": "Threads", "x": "Bluesky"}
JSON_RE = re.compile(r"<!-- engagement-metrics-json\s*\n(.*?)\n-->", re.S)
JST = dt.timezone(dt.timedelta(hours=9))


def _num(v):
    return float(v) if isinstance(v, (int, float)) else 0.0


def post_score(channel, metrics):
    """1 本の反応の強さ。返信は会話になりやすいので 2 倍。Threads は 1000 表示あたり、Bluesky は本数あたり。"""
    act = (_num(metrics.get("いいね")) + 2 * _num(metrics.get("返信"))
           + _num(metrics.get("リポスト")) + _num(metrics.get("引用")))
    if channel == "Threads":
        imp = _num(metrics.get("表示"))
        return 1000.0 * act / imp if imp > 0 else None
    return act


def parse_records(bodies, day=DAY):
    """#140 のコメント本文から、図解・記事以外の投稿の day 日後の値を (SNS, id) ごとに 1 件 (後が勝つ)。"""
    out = {}
    for body in bodies:
        for m in JSON_RE.finditer(body or ""):
            # 壊れた 1 ブロックで他のコメントまで捨てない
            try:
                blob = json.loads(m.group(1))
                target = dt.date.fromisoformat(str(blob.get("target_date")))
                days_ago = int(blob.get("days_ago", 3))
                records = list(blob.get("records") or [])
            except (ValueError, TypeError, AttributeError):
                continue
            if days_ago != day:
                continue
            for rec in records:
                if not isinstance(rec, dict) or rec.get("category") not in ("daily", "news"):
                    continue
                if not isinstance(rec.get("metrics"), dict) or not rec.get("id"):
                    continue
                out[(str(rec.get("channel")), str(rec["id"]))] = {
                    "channel": str(rec.get("channel")), "date": target, "category": rec["category"],
                    "subcategory": str(rec.get("subcategory") or ""), "text": str(rec.get("text") or ""),
                    "metrics": rec["metrics"],
                }
    return list(out.values())


def allocate(scores, batch, floor=FLOOR):
    """型ごとの本数。各型 floor 本を先に配り、残りを反応の強さの比で配る (最大剰余)。"""
    subs = sorted(scores)
    base = {s: floor for s in subs}
    rest = batch - floor * len(subs)
    if rest <= 0:
        return base
    total = sum(max(scores[s], 0.0) for s in subs)
    if total <= 0:
        shares = {s: rest / float(len(subs)) for s in subs}
    else:
        shares = {s: rest * max(scores[s], 0.0) / total for s in subs}
    for s in subs:
        base[s] += int(shares[s])
    left = rest - sum(int(shares[s]) for s in subs)
    for s in sorted(subs, key=lambda k: (-(shares[k] - int(shares[k])), k))[:left]:
        base[s] += 1
    return base


def _clip(text, n=140):
    return re.sub(r"\s+", " ", text).strip()[:n]


def summarize(records, today, batch, weeks=WEEKS):
    """レーンのチャネル → {types, quota, top, low, n}。データの無いチャネルは入れない。"""
    since = today - dt.timedelta(days=7 * weeks)
    out = {}
    for lane_ch, metrics_ch in LANE_TO_METRICS.items():
        recs = [r for r in records if r["channel"] == metrics_ch and since <= r["date"] < today]
        if not recs:
            continue
        scored = []
        for r in recs:
            sc = post_score(metrics_ch, r["metrics"])
            if sc is not None:
                scored.append((sc, r))
        if not scored:
            continue
        types = {}
        for sub in SUBS:
            ss = [(sc, r) for sc, r in scored if r["category"] == "daily" and r["subcategory"] == sub]
            if not ss:
                continue
            imps = [_num(r["metrics"].get("表示")) for _, r in ss if "表示" in r["metrics"]]
            types[sub] = {
                "n": len(ss),
                "score": round(statistics.mean(sc for sc, _ in ss), 2),
                "views_median": statistics.median(imps) if imps else None,
                "replies": int(sum(_num(r["metrics"].get("返信")) for _, r in ss)),
            }
        news = [(sc, r) for sc, r in scored if r["category"] == "news"]
        if news:
            types["news"] = {"n": len(news), "score": round(statistics.mean(sc for sc, _ in news), 2),
                             "views_median": None, "replies": int(sum(_num(r["metrics"].get("返信")) for _, r in news))}
        quota = None
        daily_types = {k: v for k, v in types.items() if k in SUBS}
        if len(daily_types) == len(SUBS) and all(v["n"] >= MIN_N for v in daily_types.values()):
            quota = allocate({k: v["score"] for k, v in daily_types.items()}, batch)
        ex = {}
        for kind in ("daily", "news"):
            ks = [(sc, r) for sc, r in scored if r["category"] == kind]
            top = sorted([t for t in ks if t[0] > 0], key=lambda t: -t[0])[:EXAMPLES]
            # 反応 0 のうち、Threads は表示の多いもの (表示されたのに反応が無い)、
            # Bluesky は表示数が取れないので新しいもの。どちらも同点は新しい順
            zero = sorted((t for t in ks if t[0] == 0), key=lambda t: str(t[1]["date"]), reverse=True)
            if metrics_ch == "Threads":
                zero.sort(key=lambda t: -_num(t[1]["metrics"].get("表示")))
            ex[kind] = {
                "top": [{"type": r["subcategory"] or kind, "text": _clip(r["text"])} for _, r in top],
                "low": [{"type": r["subcategory"] or kind, "text": _clip(r["text"])} for _, r in zero[:EXAMPLES]],
            }
        out[lane_ch] = {"n": len(scored), "since": since.isoformat(), "types": types, "quota": quota,
                        "examples": ex, "metrics_channel": metrics_ch}
    return out


def fetch_bodies(env, now=None):
    """#140 のコメント本文を読む。読めなければ None。

    コメントは古い順に返るので、件数が増えても直近を落とさないよう since (更新日時) で窓の分だけ取る。
    """
    bodies = []
    since = ""
    if now is not None:
        since = "&since=" + (now - dt.timedelta(days=7 * WEEKS + DAY + 7)).strftime("%Y-%m-%dT%H:%M:%SZ")
    for page in range(1, MAX_PAGES + 1):
        chunk = env.gh_json(["api", "repos/%s/issues/%d/comments?per_page=100%s&page=%d"
                             % (METRICS_REPO, METRICS_ISSUE, since, page)])
        if chunk is None:
            return None
        if not isinstance(chunk, list):
            return None
        if not chunk:
            return bodies
        bodies += [str(c.get("body") or "") for c in chunk if isinstance(c, dict)]
    return bodies


def _valid(summary):
    """キャッシュの中身がプロンプトに使える形か (壊れていたら読み直す)。"""
    if not isinstance(summary, dict):
        return False
    for v in summary.values():
        if not isinstance(v, dict) or not isinstance(v.get("types"), dict) or not isinstance(v.get("examples"), dict):
            return False
        if not all(k in v for k in ("n", "since", "metrics_channel", "quota")):
            return False
    return True


def load(env, state_dir, now, batch, fetch=True):
    """キャッシュが新しければそれを、古ければ #140 を読み直して要約を返す。失敗は {} (レーンは止めない)。

    fetch=False (dry-run) は gh を呼ばず、キャッシュがあればそれだけを使う。
    """
    path = Path(state_dir) / CACHE_NAME
    try:
        cached = json.loads(path.read_text(encoding="utf-8"))
        at = dt.datetime.fromisoformat(cached["fetched_at"])
        summary = cached.get("summary")
        if _valid(summary) and cached.get("batch") == batch:
            if not fetch or (now - at).total_seconds() < CACHE_TTL_H * 3600:
                return summary
    except (OSError, ValueError, KeyError, TypeError):
        pass
    if not fetch:
        return {}
    bodies = fetch_bodies(env, now)
    if bodies is None:
        return {}
    today = now.astimezone(JST).date()
    summary = summarize(parse_records(bodies), today, batch)
    try:
        path.write_text(json.dumps({"fetched_at": now.isoformat(), "batch": batch, "summary": summary},
                                   ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass
    return summary


def prompt_lines(feedback, kind, lane_ch):
    """プロンプトに貼る節。手がかりが無ければ空。"""
    fb = (feedback or {}).get(lane_ch) if isinstance(feedback, dict) else None
    if not isinstance(fb, dict):
        return []
    types = fb.get("types") or {}
    ex = (fb.get("examples") or {}).get(kind) or {}
    has_stats = any(s in types for s in SUBS) if kind == "daily" else "news" in types
    if not has_stats and not ex.get("top") and not ex.get("low"):
        return []
    lines = ["### %s の直近 %d 週の反応 (手がかり。元のプロンプトのルールが優先)" % (lane_ch, WEEKS),
             "- 反応の強さ = (いいね + 返信×2 + リポスト + 引用)%s。%s の %d 本 (%s から) の 3 日後の値。"
             % (" / 表示 × 1000" if fb["metrics_channel"] == "Threads" else " / 本", fb["metrics_channel"], fb["n"], fb["since"])]
    if kind == "daily":
        for sub in SUBS:
            t = types.get(sub)
            if t:
                lines.append("- %s: %d 本・反応の強さ %s・返信 %d" % (sub, t["n"], t["score"], t["replies"]))
        if fb.get("quota"):
            lines.append("- 今回の型ごとの本数の目安 (反応の良い型に寄せつつ、どの型も 1 本は書いて試し続ける): "
                         + "、".join("%s %d" % (k, v) for k, v in sorted(fb["quota"].items(), key=lambda kv: -kv[1])))
    elif types.get("news"):
        t = types["news"]
        lines.append("- news: %d 本・反応の強さ %s・返信 %d" % (t["n"], t["score"], t["replies"]))
    if ex.get("top"):
        lines.append("- 反応が多かった例 (題材・言い回しは真似しない。何が受けたかだけ参考にする):")
        lines += ["  - [%s] %s" % (e["type"], e["text"]) for e in ex["top"]]
    if ex.get("low"):
        lines.append("- %s (同じ書き方を避ける):" % ("表示されたのに反応が無かった例" if fb["metrics_channel"] == "Threads"
                                                  else "反応が無かった例"))
        lines += ["  - [%s] %s" % (e["type"], e["text"]) for e in ex["low"]]
    lines.append("")
    return lines
