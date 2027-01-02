#!/usr/bin/env python3
"""kw_ledger.py — omcha.jp / navi.omcha.jp 共通のキーワード台帳 (omcha-ops#97 P0/P1)。

## 何を1つにして、何を分けるか

**1つにするのは「器」だけ。** 語の外部属性 (検索ボリューム・SD・月別推移) は
サイトに依存しないので、2つのリポで別々に取ると API 呼び出しが二重になるうえ、
取得日がずれて**同じ語に2つの真実**ができる。

**採否のスコアは分ける。** omcha は自 GSC が厚く外部ボリュームが要るのは
「まだ順位が無い語」だけ。navi は自 GSC が使えず (母数が薄くボットまみれ)、
外部 + WP 需要が主で、さらに Amazon の在庫という供給ゲートが要る。
式を1本にするとどちらかの罠を踏むので、**本スクリプトはスコアを持たない。**

**共通化の最大の利得は host crowding。** omcha.jp と navi.omcha.jp は同一ホスト族
なので「この語をどちらが担当するか」は本来1か所で決める問題。`assign.jsonl` が
それを持ち、`report` が衝突を機械で見つける。

設計の正本は omcha-ops の `analysis/2026-09-07-keyword-ledger-design.md`。

## 置き場所

本スクリプトは public 側 (`omochairo/amazon`)、**データは private の omcha-ops**
(`data/keywords/`)。機密なのは出力であってコードではない (CLAUDE.md)。
既定パスはスクリプト位置ではなく**カレントディレクトリ相対**で、omcha-ops を
作業ディレクトリにして実行する。

    cd path/to/omcha-ops
    python path/to/amazon/scripts/kw_ledger.py stats

## 取得は Claude、記録はこのスクリプト

Ubersuggest MCP は Claude からしか呼べず、スクリプトからも CI からも叩けない。
したがって台帳の更新は「セッションの作業」であって cron ではない。

    1. next                    今日の 100 語を出す (予約が先・台帳の裾は後)
    2. (Claude が keyword_overview を 12 語ずつ並列で叩く)
    3. merge <batch.json>      返り値を追記する
    4. next が 0 になるまで繰り返す

語リストを直に指定したいときだけ `todo <keywords.txt>` を使う。

`keyword_suggestions` (面) → `keyword_overview` (点) の順は変えない。節約のため
ではなく、自分で思いつかない語が出てくるから。`keyword_metrics` の
`search_difficulty` は月次クォータを食うので使わない。

## 1 日 100 レポートしか引けない (2026-09-08 に境界を確定)

`keyword_overview` も `match_keywords` も **同じ日次 100 レポート枠**を食う。
枠が尽きると両方が `HTTP 403 daily reports limit: 100` を返す。**枠はちょうど 100 で、
101 回目が 403。** リセットは 00:00 UTC = **09:00 JST**。**繰り越されない。**

`serp_analysis` は**この枠を1件も食わない** (2026-09-08 実測。6 回叩いたあとに
`keyword_overview` が 100 回通った)。

**枠の使い道を決めることがこの台帳の主な仕事**であって、全件を測ることではない。
台帳の裾 (競合CSV由来の未判定語) は測っても CSV とほぼ同じ値が返るだけで、記事は
1 本も増えない。**記事を書くために要る語が先**なので、**毎日の入口は `next`** で、
出すのは予約 `queue.d/` の語だけ (余った枠は使わずに残す)。裾を掘ると人が決めた日だけ
`next --include-tail` か `refetch-queue` を使う。

## 枠の消化を記録する (omcha-ops#179 A2)

**消化率がどこにも残っていないと、枠が丸ごと裾に流れても後から気づけない**
(2026-09-09 omcha-ops#155)。`merge` は `results` の件数 (= 実際に MCP を叩いた回数)
を `--quota` (既定 `data/keywords/quota.jsonl`) へ自動で追記する。**候補の件数
(`next` の出力行数) ではなく、実際に取れた結果の件数で数える。**

内訳 (予約 `queue.d/` 由来 / 台帳の裾由来) を残したいときは、`next --reserved-only`
と `refetch-queue` を分けて呼び、それぞれ `merge --origin queue` /
`merge --origin tail` で追記する。1本の `next` (裾込み) をそのまま流したときは
`--origin` を省略してよい (既定 `unknown`)。

    python $KW quota-status              # 今日まだ枠が残っているか
    python $KW quota-report --days 30    # 過去30日の消化率
    python $KW quota-exhausted           # 403 に当たったら記録する (自動化しない)

**日付は UTC 暦日で切る。** 枠のリセットは 00:00 UTC = 09:00 JST なので、UTC の
暦日がそのままリセット境界と一致する。JST の `date.today()` を素朴に使うと
0:00〜9:00 JST に使った分を「まだリセットされていない前日ぶん」なのに当日付けに
してしまう。

## external.jsonl は append-only

再取得は**上書きせず追記**する。最新は `fetched_at` が最大の行。当時の数字を消すと
半年後に「効かなかった」を検証できない。

## 未測定と SV=0 を混ぜない

`monthly_searches` が空配列なら**未測定** (2026-09-06 実測で確実な印)。そのとき
`seo_difficulty` は 4/12/17/20 が機械的に入るだけで意味を持たないので読まない。
`measured=False` の語を「需要が無い」と読むのが、この台帳で一番やりやすい誤り。

## 表記ゆれは norm で1つに畳む

`norm` は `build_demand_keywords.normalize_key` (NFKC + 小文字 + 空白完全除去)。
「箱根 子連れ」と「箱根子連れ」は別レコードで返ってくるので、**足すと二重に数える**。
"""
from __future__ import annotations

import argparse
import collections
import datetime
import hashlib
import io
import json
import os
import pathlib
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import build_demand_keywords as bdk  # noqa: E402

normalize_key = bdk.normalize_key

DEFAULT_EXTERNAL = "data/keywords/external.jsonl"
DEFAULT_ASSIGN = "data/keywords/assign.jsonl"
DEFAULT_QUEUE_DIR = "data/keywords/queue.d"
DEFAULT_QUOTA = "data/keywords/quota.jsonl"
# K8 の毎朝の選別 (omcha-ops seed_screen.py) の記録。state=no_data は
# 「Ubersuggest にデータが無い語」で、測っても数字が出ない (omcha-ops#999)
DEFAULT_SCREEN = "data/keywords/screen.jsonl"
# omcha-ops の scripts/seeds.py `SCREEN_NO_DATA_DAYS` と同じ値にしておく
DEFAULT_SCREEN_NO_DATA_DAYS = 90
# 検索量の窓口 (omcha-ops kw_desk.py・Google Ads API) の記録。新記事の語は書く前に
# ここで測るので、同じ語を翌朝の枠でもう一度測らない (omcha-ops#944)
DEFAULT_DESK = "data/keywords/desk.jsonl"
# 窓口の記録で済ませる予約ファイル (新記事 `001-newpost-*`・種 `070-seed-*`)。どちらも
# 使う側が窓口の数字を読む。出張などの予約は台帳だけを読むので入れない
DESK_QUEUE_RE = re.compile(r"^\d+-(newpost|seed)-")
# 種の語を毎朝 Google Ads API で測った記録 (omcha-ops seed_screen_api.py)。読むのは種の側の
# 道具だけなので、種の予約 `070-seed-*` にだけ効かせる (omcha-ops#1921)
DEFAULT_SCREEN_API = "data/keywords/screen_api.jsonl"
SEED_QUEUE_RE = re.compile(r"^\d+-seed-")
DEFAULT_LOC_ID = 2392   # Japan。location_suggest で引いた実 ID 以外を入れない
DEFAULT_LANGUAGE = "ja"
# 採否を分けた語 (assign に載っている語) だけを再取得する間隔。全件リフレッシュは
# 台帳を汚すだけで見返りが無い。
DEFAULT_STALE_DAYS = 90
# Ubersuggest tier0 の日次レポート枠。00:00 UTC = 09:00 JST でリセットされ、
# 繰り越されない (docs/ubersuggest.md 実測)。
DEFAULT_DAILY_LIMIT = 100
SITES = ("omcha", "navi")
ROLES = ("primary", "secondary", "avoid")
QUOTA_ORIGINS = ("queue", "tail", "unknown")


def _today() -> str:
    return datetime.date.today().isoformat()


def quota_date(now: datetime.datetime | None = None) -> str:
    """枠の「日」を表す文字列 (UTC 暦日)。

    Ubersuggest tier0 の日次枠は 00:00 UTC にリセットされる。これは日本時間の
    09:00 と同じ瞬間なので、UTC の暦日をそのまま鍵にすれば JST の 09:00 境界と
    ずれない。逆に `datetime.date.today()` (ローカル/JST 時計) をそのまま使うと、
    JST 00:00〜09:00 に使った分が「まだリセット前の前日ぶん」であるにも関わらず
    当日付けとして記録されてしまう (omcha-ops#179 R2-1)。
    """
    return (now or datetime.datetime.now(datetime.timezone.utc)).date().isoformat()


def record_quota_event(path: pathlib.Path, event: str, date: str | None = None,
                       **fields) -> dict:
    """枠の使われ方を1行追記する (append-only)。"""
    now = datetime.datetime.now(datetime.timezone.utc)
    row = {"date": date or quota_date(now), "event": event,
           "recorded_at": now.isoformat(timespec="seconds").replace("+00:00", "Z")}
    row.update(fields)
    append_jsonl(path, [row])
    return row


def summarize_quota(rows: list[dict], date: str) -> dict:
    """1日ぶんの `merge`/`exhausted` イベントを集計する。

    その日の行が1つも無ければ「0 件・枯渇なし」を返す。これは「未記録」では
    なく「その日は枠を使わなかった」という積極的な 0 (受け入れ基準参照)。

    **「作業したが merge を忘れた/失敗した」も同じ 0 になる** (omcha-ops#182 指摘4)。
    `merge` 自体は自動記録 (人が別途 quota.jsonl に書く工程は無い) なので、
    記録が落ちるとすれば merge 自体が実行されなかった場合に限られ、その時点で
    既に `keyword_overview` の結果を `external.jsonl` にも書けていない
    (=作業が完了していない) ため実害は小さいと判断し、記録側に「作業した
    印」を別途持たせる複雑化はしない。
    """
    by_origin: dict[str, int] = collections.Counter()
    used = 0
    exhausted = False
    for r in rows:
        if r.get("date") != date:
            continue
        if r.get("event") == "merge":
            n = r.get("count") or 0
            used += n
            by_origin[r.get("origin") or "unknown"] += n
        elif r.get("event") == "exhausted":
            exhausted = True
    return {"date": date, "used": used, "by_origin": dict(by_origin),
            "exhausted": exhausted}


def read_jsonl(path: pathlib.Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    with io.open(path, encoding="utf-8") as f:
        for line_no, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError as e:
                print("skip malformed line %d in %s: %s" % (line_no, path, e),
                      file=sys.stderr)
                continue
            if isinstance(row, dict):
                out.append(row)
    return out


def append_jsonl(path: pathlib.Path, rows: list[dict]) -> None:
    if not rows:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with io.open(path, "a", encoding="utf-8", newline="\n") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


# --------------------------------------------------------------------------
# 台帳の読み


def latest(rows: list[dict]) -> dict[tuple, dict]:
    """(norm, loc_id, language) -> 最新の1行。

    append-only なので同じキーが複数回現れる。`fetched_at` が最大のものを採る。
    同着 (同じ日に取り直した) はファイルの後ろ = 追記順で新しい方。
    """
    out: dict[tuple, dict] = {}
    for r in rows:
        key = (r.get("norm"), r.get("loc_id"), r.get("language"))
        cur = out.get(key)
        if cur is None or (r.get("fetched_at") or "") >= (cur.get("fetched_at") or ""):
            out[key] = r
    return out


def measured(row: dict) -> bool:
    """未測定 (プレースホルダ) でないか。

    `measured` を明示的に持っている行はそれを信じる。持っていない古い行は
    monthly_searches の有無で見る。
    """
    if "measured" in row:
        return bool(row["measured"])
    return bool(row.get("monthly_searches"))


# --------------------------------------------------------------------------
# 取り込み (P0 移行 / P1 merge)


def months(monthly) -> list[dict]:
    """MCP の [{"period":"202507","search_volume":N}] を {"month":"2025-07"} に直す。

    period のままだと並べ替えと突き合わせのたびに解釈が要る。
    """
    out = []
    for m in monthly or []:
        p = str(m.get("period") or m.get("month") or "")
        digits = p.replace("-", "")
        if len(digits) == 6 and digits.isdigit():
            month = "%s-%s" % (digits[:4], digits[4:])
        else:
            month = p
        out.append({"month": month,
                    "volume": m.get("search_volume", m.get("volume"))})
    return out


def row_from_mcp(r: dict, loc_id: int, language: str, block: str,
                 fetched_at: str, source: str = "mcp:keyword_overview") -> dict:
    monthly = months(r.get("monthly_searches"))
    return {
        "keyword": r.get("keyword"),
        "norm": normalize_key(r.get("keyword")),
        "loc_id": loc_id,
        "language": language,
        "sv": r.get("search_volume"),
        "sd": r.get("seo_difficulty"),
        "cpc": r.get("cpc"),
        "competition": r.get("competition"),
        "paid_difficulty": r.get("paid_difficulty"),
        "search_intent": r.get("search_intent"),
        "monthly_searches": monthly,
        # 空配列 = 未測定。SV=0 と区別する唯一の印なので必ず立てる。
        "measured": bool(monthly),
        "source": source,
        "block": block,
        "fetched_at": fetched_at,
    }


def cmd_import_cache(args) -> int:
    """omcha-ops の data/ubersuggest/cache.jsonl を台帳へ移す (P0)。"""
    ext = pathlib.Path(args.external)
    have = latest(read_jsonl(ext))
    added = skipped = 0
    new_rows = []
    for r in read_jsonl(pathlib.Path(args.src)):
        loc_id = r.get("loc_id", DEFAULT_LOC_ID)
        language = r.get("language", DEFAULT_LANGUAGE)
        row = row_from_mcp(r, loc_id, language, r.get("block", ""),
                           r.get("fetched") or args.fetched_at or _today())
        key = (row["norm"], loc_id, language)
        if not row["norm"] or key in have:
            skipped += 1
            continue
        new_rows.append(row)
        have[key] = row
        added += 1
    append_jsonl(ext, new_rows)
    print("import-cache: added=%d skipped=%d" % (added, skipped))
    return 0


def cmd_import_navi(args) -> int:
    """navi の data/analytics/ubersuggest_demand.json を台帳へ移す (P0)。

    こちらは競合ドメインの CSV エクスポート由来で、**月別推移も取得日も無い**。
    したがって `measured` を MCP と同じ根拠では決められない。volume>0 の行だけ
    measured=True にし、全行に `measured_unknown` を立てて「判定していない」ことを
    残す。**後から MCP で取り直す対象**という意味であって、需要が無いという意味では
    ない (0 を「需要なし」と読むのがこの台帳で一番やりやすい誤り)。

    loc/lang も CSV には無い。競合は全て日本のおもちゃサイトなので 2392/ja と
    みなすが、`source` を見れば仮定だと分かるようにしておく。
    """
    ext = pathlib.Path(args.external)
    data = json.loads(io.open(args.src, encoding="utf-8").read())
    have = latest(read_jsonl(ext))
    fetched_at = (data.get("generated_at") or "")[:10] or _today()
    added = skipped = 0
    new_rows = []
    for r in data.get("keywords", []):
        keyword = r.get("raw_query") or r.get("query")
        norm = normalize_key(keyword)
        if not norm:
            continue
        key = (norm, DEFAULT_LOC_ID, DEFAULT_LANGUAGE)
        if key in have:
            skipped += 1
            continue
        volume = r.get("volume")
        row = {
            "keyword": keyword,
            "norm": norm,
            "loc_id": DEFAULT_LOC_ID,
            "language": DEFAULT_LANGUAGE,
            "sv": volume,
            "sd": r.get("seo_difficulty"),
            "monthly_searches": [],
            "measured": bool(volume),
            "measured_unknown": True,
            "source": "csv:competitor-export",
            "block": args.block,
            "fetched_at": fetched_at,
            "extra": {
                "sites": r.get("sites"),
                "competitor_position": r.get("competitor_position"),
                "suspect_volume": r.get("suspect_volume"),
            },
        }
        new_rows.append(row)
        have[key] = row
        added += 1
    append_jsonl(ext, new_rows)
    print("import-navi: added=%d skipped=%d (fetched_at=%s)"
          % (added, skipped, fetched_at))
    return 0


def read_keywords(path: pathlib.Path) -> list[tuple[str, str]]:
    """1行1語。`#` 始まりはブロック見出しで、直後の語に付く。"""
    out = []
    block = ""
    with io.open(path, encoding="utf-8") as f:
        for line in f:
            s = line.strip()
            if not s:
                continue
            if s.startswith("#"):
                block = s.lstrip("#").strip()
                continue
            out.append((s, block))
    return out


def cmd_todo(args) -> int:
    have = latest(read_jsonl(pathlib.Path(args.external)))
    stale_before = None
    if args.refresh_stale:
        stale_before = (datetime.date.today()
                        - datetime.timedelta(days=args.stale_days)).isoformat()
    seen = set()
    n = 0
    for kw, _block in read_keywords(pathlib.Path(args.src)):
        norm = normalize_key(kw)
        if not norm or norm in seen:
            continue
        seen.add(norm)
        row = have.get((norm, args.loc_id, args.language))
        if row is None:
            print(kw)
            n += 1
        elif stale_before and (row.get("fetched_at") or "") < stale_before:
            print(kw)
            n += 1
    print("# todo=%d / listed=%d" % (n, len(seen)), file=sys.stderr)
    return 0


def load_wp_owned(path: pathlib.Path, pos_max: float,
                  min_clicks: float) -> set[str]:
    """WP が既に取っている語 (norm)。ブリッジ (wp_demand.jsonl) を読む。

    omcha.jp と navi.omcha.jp は同一ホスト族なので、WP が上位で取っている語を
    navi で狙っても露出は増えず枠を食い合う。**その語に日次 100 枠を使うのは無駄**
    なので取り直しの対象から外す。判定は navi の rank guard と同じ AND 条件。
    """
    owned = set()
    if not path or not path.exists():
        return owned
    for r in read_jsonl(path):
        norm = r.get("norm") or normalize_key(r.get("query"))
        if not norm:
            continue
        pos = r.get("position")
        clicks = r.get("clicks")
        if isinstance(pos, (int, float)) and isinstance(clicks, (int, float)):
            if pos <= pos_max and clicks >= min_clicks:
                owned.add(norm)
    return owned


def load_keep_list(path: pathlib.Path) -> set[str]:
    """取り直しを絞り込むための語リスト (norm の集合)。

    navi の `data/demand_keywords.json` (`keywords[].keyword` と `source_queries`)
    と、1行1語のテキストの両方を受ける。

    **なぜ絞るか (2026-09-07 実測):** 台帳の未判定 5,292 語を CSV volume の降順で
    流すと 53 日かかる。一方 navi の需要パイプラインが実際に採っているのは 220 語で、
    台帳の未判定ぶんと重なるのは **158 語** = 2 日で終わる。
    **枠は「使う語」に割り当てる。**
    """
    keep = set()
    text = io.open(path, encoding="utf-8").read()
    if path.suffix == ".json":
        data = json.loads(text)
        for k in data.get("keywords", []):
            if isinstance(k, str):
                keep.add(normalize_key(k))
                continue
            keep.add(normalize_key(k.get("keyword")))
            for q in k.get("source_queries") or []:
                keep.add(normalize_key(q))
    else:
        for line in text.splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                keep.add(normalize_key(line))
    keep.discard("")
    return keep


_VARIANT_DROP = re.compile(r"[の・ー\s]")
_VARIANT_TOKEN_DROP = re.compile(r"[・ー]")


def variant_keys(keyword: str) -> set[str]:
    """表記揺れを 1 つにまとめるキー 2 つ。どちらかが一致すれば揺れとみなす。

    1. 語順はそのまま、空白・「の」・「・」・長音を落とす (`トミカ バケツ` = `トミカのバケツ`、
       `ハロウィン 絵本` = `ハロウィーン絵本`)
    2. 空白で区切った語を並べ替える (`トミカ ハイエース` = `ハイエース トミカ`)。
       **文字単位では並べ替えない** — `トミカ 12` と `トミカ 21` が同じになる

    Ubersuggest はこうした揺れに同じ SV/SD を返すことが多い (2026-10-05 実測)。
    **同じ値が返るとは限らない。** 台帳で両方とも実測済みの組のうち SV が一致したのは約 8 割で、
    語順違いは大きく違う組がある。だから外さずに**後回し**にする (`refetch_candidates`)。
    """
    ordered = _VARIANT_DROP.sub("", normalize_key(keyword))
    tokens = sorted(_VARIANT_TOKEN_DROP.sub("", t) for t in bdk.normalize(keyword).split())
    return {"o:" + ordered, "t:" + " ".join(t for t in tokens if t)}


def refetch_candidates(args, cur, also_taken=()):
    """台帳の裾 (CSV 由来・未判定) から取り直し候補を優先順に返す。

    優先順位:
      1. `suspect_volume` を外す — CSV の集計崩れ (実測: たまごっち 1,000,000)。
         測り直す価値ではなく、CSV 側の値が壊れている印
      2. WP が既に取っている語を外す — navi では使えないので枠の無駄
      3. `--keep-list` があれば、そこに載っている語だけに絞る (load_keep_list 参照)
      4. 残りを CSV volume の降順。**CSV の値は当てにならないから測り直すのだが、
         順番を決める材料は他に無い。**「大きいと言われている語から確かめる」という
         意味であって、値を信じているわけではない
      5. **表記揺れは最後に回す** (`variant_keys`) — 実測済みの語・`also_taken` (同じ日に予約から
         出す語) の揺れと、裾の中で後に来る揺れ。
         8 割は同じ値が返るだけで枠を 1 つ食う (2026-10-05)。裾は 4,000 語あって 1 日 100 語しか
         引けないので、後回しにすれば実質は測られないが、他を測り尽くしたら測る
    """
    owned = load_wp_owned(pathlib.Path(args.wp_demand) if args.wp_demand else None,
                          args.guard_pos_max, args.guard_min_clicks)
    keep = load_keep_list(pathlib.Path(args.keep_list)) if args.keep_list else None
    cand = []
    n_suspect = n_owned = n_offlist = 0
    for r in cur.values():
        if not r.get("measured_unknown"):
            continue
        if args.source and r.get("source") != args.source:
            continue
        if (r.get("extra") or {}).get("suspect_volume"):
            n_suspect += 1
            continue
        if r.get("norm") in owned:
            n_owned += 1
            continue
        if keep is not None and r.get("norm") not in keep:
            n_offlist += 1
            continue
        cand.append(r)
    cand.sort(key=lambda r: (-(r.get("sv") or 0), r.get("norm") or ""))
    # 実測済み (measured_unknown でない) の語・今日の予約語の揺れと、裾の中で 2 つ目以降の揺れは最後に回す
    seen = set()
    for r in cur.values():
        if not r.get("measured_unknown"):
            seen |= variant_keys(r.get("keyword") or r.get("norm") or "")
    for kw in also_taken:
        seen |= variant_keys(kw)
    uniq, later = [], []
    for r in cand:
        ks = variant_keys(r.get("keyword") or r.get("norm") or "")
        if ks & seen:
            later.append(r)
            continue
        seen |= ks
        uniq.append(r)
    n_variant = len(later)
    return uniq + later, {"suspect": n_suspect, "owned": n_owned, "offlist": n_offlist,
                          "variant": n_variant,
                          "wp_demand_empty": (not owned and bool(args.wp_demand))}


def cmd_refetch_queue(args) -> int:
    """取り直しの「今日のぶん」を優先順に出す (台帳の裾だけを見る)。

    1 日 100 レポートしか引けない (docstring 参照) ので、全件を機械的に流すと
    50 日かかる。順番そのものが成果を決めるため、根拠を stderr に必ず出す。

    **毎日の入口は `next` を使う。** こちらは裾しか見ないので、予約 (queue.d/) が
    入っていても無視して裾を掘る。裾だけを見たいと分かっているときに使う。
    """
    cur = latest(read_jsonl(pathlib.Path(args.external)))
    cand, ex = refetch_candidates(args, cur)
    for r in cand[:args.limit]:
        print(r.get("keyword"))
    print("# queue: 候補 %d / 出力 %d / 除外 suspect=%d wp既得=%d リスト外=%d 表記揺れは後回し=%d (残り %d)"
          % (len(cand), min(args.limit, len(cand)), ex["suspect"], ex["owned"],
             ex["offlist"], ex["variant"], max(0, len(cand) - args.limit)), file=sys.stderr)
    if ex["wp_demand_empty"]:
        print("# 注意: WP 既得の語が 0 件。%s を読めているか確認する"
              % args.wp_demand, file=sys.stderr)
    return 0


def load_reserved(dirpath: pathlib.Path, cur, loc_id: str, language: str,
                  stale_before):
    """予約キュー (queue.d/) の未取得語を、優先順に返す。

    **ファイル名の辞書順が優先順位。** `010-...` `020-...` のように数字を先頭に
    置いて並べる。ファイル内では書いた順。`#` 行はブロック見出しで直後の語に付く
    (read_keywords と同じ)。

    戻り値は (keyword, block, ファイル名) のリスト。**まだ測っていない語だけを返す。**
    台帳に行があっても `measured_unknown` (CSV 由来で測定の有無すら分からない) は
    「未取得」として残す — 競合CSV に載っている語が trip の予約に出てくることは普通に
    あり、そこで落とすと**予約に書いたのに永久に出てこない**ことになる。
    """
    out = []
    if not dirpath or not dirpath.exists():
        return out
    seen = set()
    for path in sorted(dirpath.glob("*.txt")):
        for kw, block in read_keywords(path):
            norm = normalize_key(kw)
            if not norm or norm in seen:
                continue
            seen.add(norm)
            row = cur.get((norm, loc_id, language))
            if row is None or row.get("measured_unknown"):
                out.append((kw, block, path.name))
            elif stale_before and (row.get("fetched_at") or "") < stale_before:
                out.append((kw, block, path.name))
    return out


def load_screen_no_data(path: pathlib.Path, today: str, days: int) -> set[str]:
    """選別で `no_data` と判定され、まだ `days` 日たっていない語の norm 集合。

    omcha-ops の `seeds.py` と同じ境界: `screened_at` が today の `days` 日前
    (含む) より前なら期限切れで、集合に入れない (データは後から付くことがある)。
    語ごとに**最新の判定**だけを見る。後で ok になった語は外す。
    """
    since = (datetime.date.fromisoformat(today)
             - datetime.timedelta(days=days)).isoformat()
    last: dict[str, dict] = {}
    for r in read_jsonl(path):
        norm = r.get("norm") or normalize_key(r.get("keyword"))
        if not norm:
            continue
        cur = last.get(norm)
        if cur is None or (r.get("screened_at") or "") >= (cur.get("screened_at") or ""):
            last[norm] = r
    return {n for n, r in last.items()
            if r.get("state") == "no_data" and (r.get("screened_at") or "") > since}


def load_desk_measured(path: pathlib.Path, since: str | None = None,
                       date_field: str = "date") -> set[str]:
    """窓口か種の選別の API で、月間の数と月ごとの数の両方が出た語の norm 集合。

    幅 (`band`) しか無い語と数字が出なかった語は入れない。窓口に数字が無くても
    Ubersuggest には有ることがある。窓口は日本・日本語だけなので、呼ぶ側が地域を確かめる。
    `since` (取り直しの境) より前に測った語も入れない。
    綴りを替えて測った行 (`measured_as`。「子供 靴」を「キッズ 靴」で測った等) は、測った綴りも
    入れる。種の予約に積まれるのはその綴りのほう (omcha-ops#1921)。
    """
    rows = [r for r in read_jsonl(path)
            if r.get("sv") is not None and r.get("monthly_searches")
            and (not since or (r.get(date_field) or "") >= since)]
    return ({r.get("norm") or normalize_key(r.get("keyword")) for r in rows}
            | {normalize_key(r.get("measured_as") or "") for r in rows}) - {""}


def drop_measured(reserved: list, done: set[str], queue_dir: pathlib.Path,
                  queue_re: re.Pattern, label: str) -> list:
    """`queue_re` に合う予約から、よそで測り終えた語 (`done`) を外す。

    同じ語がほかの予約にもあれば、そちらのために残す (load_reserved は先のファイル名しか返さない)。
    """
    if not done:
        return reserved
    for path in queue_dir.glob("*.txt"):
        if not queue_re.match(path.name):
            done = done - {normalize_key(kw) for kw, _block in read_keywords(path)}
    kept = [t for t in reserved
            if not (queue_re.match(t[2]) and normalize_key(t[0]) in done)]
    if len(kept) != len(reserved):
        print("# next: %s %d 語外した" % (label, len(reserved) - len(kept)), file=sys.stderr)
    return kept


def cmd_next(args) -> int:
    """**今日の 100 語を出す。毎日の入口はこれ。**

    枠は 1 日 100 レポートで**繰り越されない。**使わなかった日の枠は消える。
    だから「何を測るか」より先に「**枠を何に向けるか**」が決まっていないといけない。

    順番:
      1. **予約キュー (`data/keywords/queue.d/*.txt`) を先に食う。**
         記事を書くために要る語 — trip の新規クラスタ、新規記事の主KWと見出し語 —
         はここに置く。**期限のある取材 (季節・休園) はここでしか表現できない。**
      2. **台帳の裾は既定で出さない。** 予約が limit に満たなければ枠は余る。
         裾 (競合CSV由来の未判定語) を測っても、CSV の値とほぼ同じ値が返るだけで
         新しい情報が増えない。人が裾を掘ると決めたときだけ `--include-tail`
         (または `refetch-queue`) で出す

    2026-09-09 に、予約の口が無かったために**枠 100 がまるごと台帳の裾に流れた**
    (omcha-ops#155)。裾は 4,998 語あり、埋めても記事は 1 本も増えない。
    **予約が入っている限り裾を掘らせない**のがこのコマンドの主な仕事。

    `--reserved-only` は既定と同じ (裾を混ぜない)。呼び出し側が意図を明示するために残してある。
    """
    cur = latest(read_jsonl(pathlib.Path(args.external)))
    stale_before = None
    if args.refresh_stale:
        stale_before = (datetime.date.today()
                        - datetime.timedelta(days=args.stale_days)).isoformat()
    reserved = load_reserved(pathlib.Path(args.queue_dir), cur,
                             args.loc_id, args.language, stale_before)
    no_data = load_screen_no_data(pathlib.Path(args.screen), _today(),
                                  args.screen_no_data_days)
    if no_data:
        n_before = len(reserved)
        reserved = [t for t in reserved if normalize_key(t[0]) not in no_data]
        if n_before != len(reserved):
            print("# next: 選別で no_data の語を予約から %d 語外した" % (n_before - len(reserved)),
                  file=sys.stderr)
    if (args.loc_id, args.language) == (DEFAULT_LOC_ID, DEFAULT_LANGUAGE):
        queue_dir = pathlib.Path(args.queue_dir)
        reserved = drop_measured(
            reserved, load_desk_measured(pathlib.Path(args.desk), stale_before),
            queue_dir, DESK_QUEUE_RE, "窓口で測り終えた語を新記事と種の予約から")
        reserved = drop_measured(
            reserved, load_desk_measured(pathlib.Path(args.screen_api), stale_before, "screened_at"),
            queue_dir, SEED_QUEUE_RE, "Google Ads API で測り終えた語を種の予約から")
    take = reserved[:args.limit]
    for kw, _block, _src in take:
        print(kw)
    by_file = {}
    for _kw, _block, src in take:
        by_file[src] = by_file.get(src, 0) + 1
    detail = " ".join("%s=%d" % (k, v) for k, v in sorted(by_file.items())) or "なし"
    print("# next: 予約から %d 語 (%s) / 予約の残り %d 語"
          % (len(take), detail, max(0, len(reserved) - len(take))), file=sys.stderr)

    room = args.limit - len(take)
    if args.reserved_only or not args.include_tail:
        if room > 0:
            print("# 裾は混ぜない (枠が %d 語あまる)。裾を掘るなら --include-tail か refetch-queue" % room,
                  file=sys.stderr)
        return 0
    if room <= 0:
        if reserved[args.limit:]:
            print("# 台帳の裾は見ていない (予約で枠が埋まった)", file=sys.stderr)
        return 0
    cand, ex = refetch_candidates(args, cur, also_taken=[kw for kw, _b, _s in take])
    if no_data:
        n_before = len(cand)
        cand = [r for r in cand
                if (r.get("norm") or normalize_key(r.get("keyword"))) not in no_data]
        if n_before != len(cand):
            print("# next: 選別で no_data の語を裾から %d 語外した" % (n_before - len(cand)),
                  file=sys.stderr)
    for r in cand[:room]:
        print(r.get("keyword"))
    print("# next: 台帳の裾から %d 語 (候補 %d / 除外 suspect=%d wp既得=%d リスト外=%d 表記揺れは後回し=%d)"
          % (min(room, len(cand)), len(cand), ex["suspect"], ex["owned"],
             ex["offlist"], ex["variant"]), file=sys.stderr)
    if ex["wp_demand_empty"]:
        print("# 注意: WP 既得の語が 0 件。%s を読めているか確認する"
              % args.wp_demand, file=sys.stderr)
    return 0


def cmd_merge(args) -> int:
    """batch.json = {"loc_id":2392,"language":"ja","block":"...","results":[<MCPの返り値>...]}

    既にある語は既定で skip する (同じ日に取り直しても情報が増えない)。
    `--refresh` で追記する — **上書きではない。** 当時の数字を残す。

    `results` の件数 = その日 Claude が実際に MCP へ投げた回数 (= 実際に消費した
    日次レポート枠) として `--quota` に記録する。`merge` が `skip` した語も
    MCP 呼び出し自体は済んでいるので枠は消費済み。**カウントは `added` ではなく
    `results` の件数で行う。**
    """
    batch = json.loads(io.open(args.src, encoding="utf-8").read())
    ext = pathlib.Path(args.external)
    have = latest(read_jsonl(ext))
    loc_id = batch.get("loc_id", DEFAULT_LOC_ID)
    language = batch.get("language", DEFAULT_LANGUAGE)
    block = batch.get("block", "")
    fetched_at = batch.get("fetched") or _today()
    added = skipped = refreshed = 0
    new_rows = []
    results = batch.get("results", [])
    for r in results:
        row = row_from_mcp(r, loc_id, language, block, fetched_at)
        if not row["norm"]:
            continue
        key = (row["norm"], loc_id, language)
        if key in have:
            if not args.refresh:
                skipped += 1
                continue
            refreshed += 1
        else:
            added += 1
        new_rows.append(row)
        have[key] = row
    append_jsonl(ext, new_rows)
    print("merge: added=%d refreshed=%d skipped=%d total=%d"
          % (added, refreshed, skipped, len(have)))
    if results:
        quota_path = pathlib.Path(args.quota)
        # **同じ batch を再実行しても枠を二重計上しない** (omcha-ops#182 指摘5)。
        # エラー後のやり直しで同じ batch.json をもう一度 merge すると、
        # external.jsonl 側は skip されて無害だが、quota.jsonl は無条件に
        # 追記していたため消化が実際の2倍に見えていた。中身のハッシュで
        # 同一 batch を検出する (ファイル名ではなく内容で判定 — コピーや
        # リネームでもすり抜けない)
        batch_id = hashlib.sha1(pathlib.Path(args.src).read_bytes()).hexdigest()[:12]
        already = any(r.get("event") == "merge" and r.get("batch_id") == batch_id
                     for r in read_jsonl(quota_path))
        if already:
            print("quota: 同じ batch (%s) を再実行したため枠の消化を二重計上しない"
                  % batch_id)
        else:
            record_quota_event(quota_path, "merge", origin=args.origin,
                               count=len(results), added=added, refreshed=refreshed,
                               skipped=skipped, batch_id=batch_id)
    return 0


# --------------------------------------------------------------------------
# 割り当て (host crowding)


def cmd_assign(args) -> int:
    """1語をどちらのサイトが担当するかを記録する。

    **これが2サイトで台帳を共有する理由。** omcha.jp と navi.omcha.jp は同一
    ホスト族なので、同じ語を両方で主軸にすると露出が増えるのではなく枠を食い合う。
    """
    norm = normalize_key(args.keyword)
    if not norm:
        raise SystemExit("keyword が空")
    row = {
        "norm": norm,
        "keyword": args.keyword,
        "site": args.site,
        "url": args.url,
        "role": args.role,
        "decided_at": args.decided_at or _today(),
        "issue": args.issue,
        "note": args.note,
    }
    append_jsonl(pathlib.Path(args.assign), [row])
    print("assign: %s %s %s (%s)"
          % (args.site, args.role, args.keyword, row["decided_at"]))
    return 0


def latest_assign(rows: list[dict]) -> dict[tuple, dict]:
    out: dict[tuple, dict] = {}
    for r in rows:
        key = (r.get("norm"), r.get("site"))
        cur = out.get(key)
        if cur is None or (r.get("decided_at") or "") >= (cur.get("decided_at") or ""):
            out[key] = r
    return out


# --------------------------------------------------------------------------
# レポート


def cmd_stats(args) -> int:
    rows = read_jsonl(pathlib.Path(args.external))
    cur = latest(rows)
    print("external.jsonl: %d 行 / %d 語 (norm × loc × lang)" % (len(rows), len(cur)))
    # 「測った結果」と「測っていない」と「判定していない」を混ぜて出さない。
    # CSV 由来 (measured_unknown) を measured に足すと、実際より測れているように見える。
    judged = [r for r in cur.values() if not r.get("measured_unknown")]
    n_measured = sum(1 for r in judged if measured(r))
    n_unknown = len(cur) - len(judged)
    print("  測定の有無を判定できた: %d 語 (measured=%d / 未測定=%d)"
          % (len(judged), n_measured, len(judged) - n_measured))
    print("  判定していない (CSV 由来・要 MCP 取り直し): %d 語" % n_unknown)
    print("  source:")
    for k, v in collections.Counter(
            r.get("source", "?") for r in cur.values()).most_common():
        print("    %-28s %5d" % (k, v))
    print("  block:")
    for k, v in collections.Counter(
            r.get("block", "") for r in cur.values()).most_common(12):
        print("    %-28s %5d" % (k or "(no block)", v))
    assigns = latest_assign(read_jsonl(pathlib.Path(args.assign)))
    if assigns:
        by_site = collections.Counter(k[1] for k in assigns)
        print("assign.jsonl: %d 件 (%s)"
              % (len(assigns),
                 " / ".join("%s=%d" % (s, n) for s, n in by_site.most_common())))
    return 0


def find_conflicts(assigns: dict[tuple, dict]) -> list[tuple[str, list[dict]]]:
    """両サイトが同じ norm を primary にしている = host crowding の衝突。"""
    by_norm: dict[str, list[dict]] = {}
    for (norm, _site), r in assigns.items():
        if r.get("role") == "primary":
            by_norm.setdefault(norm, []).append(r)
    return [(n, rs) for n, rs in sorted(by_norm.items()) if len(rs) > 1]


def find_stale(assigns: dict[tuple, dict], cur: dict[tuple, dict],
               stale_days: int) -> list[dict]:
    """assign に載っているのに外部データが古い / そもそも無い語。

    全件を鮮度管理するのは無駄なので、**採否を分けた語だけ**を見る。
    """
    limit = (datetime.date.today() - datetime.timedelta(days=stale_days)).isoformat()
    newest: dict[str, str] = {}
    for (norm, _loc, _lang), r in cur.items():
        f = r.get("fetched_at") or ""
        if f > newest.get(norm, ""):
            newest[norm] = f
    out = []
    for (norm, site), _a in sorted(assigns.items()):
        f = newest.get(norm)
        if f is None:
            out.append({"norm": norm, "site": site, "reason": "台帳に無い",
                        "fetched_at": None})
        elif f < limit:
            out.append({"norm": norm, "site": site, "reason": "%dd 超" % stale_days,
                        "fetched_at": f})
    return out


def cmd_report(args) -> int:
    cur = latest(read_jsonl(pathlib.Path(args.external)))
    assigns = latest_assign(read_jsonl(pathlib.Path(args.assign)))

    conflicts = find_conflicts(assigns)
    print("## host crowding の衝突 (両サイトが primary) — %d 件" % len(conflicts))
    for norm, rs in conflicts:
        print("  %s" % norm)
        for r in rs:
            print("    %-6s %s" % (r.get("site"), r.get("url") or "-"))
    if not conflicts:
        print("  (無し)")

    stale = find_stale(assigns, cur, args.stale_days)
    print("\n## 採否を分けた語のうち外部データが古い — %d 件" % len(stale))
    for s in stale:
        print("  %-24s %-6s %s (%s)"
              % (s["norm"], s["site"], s["reason"], s["fetched_at"] or "-"))
    if not stale:
        print("  (無し)")

    unmeasured = [r for r in cur.values()
                  if not measured(r) and not r.get("measured_unknown")]
    print("\n## 未測定 (monthly_searches が空) — %d 語" % len(unmeasured))
    print("  **需要が無いという意味ではない。** 言い換え (裸の商品名・別表記・かな/カナ)")
    print("  を次のバッチに入れて測り直す。掛け合わせを増やすほどここに落ちる。")
    for r in sorted(unmeasured, key=lambda r: r.get("keyword") or "")[:args.limit]:
        print("    %s" % r.get("keyword"))
    if len(unmeasured) > args.limit:
        print("    ... 他 %d 語" % (len(unmeasured) - args.limit))
    return 0


# --------------------------------------------------------------------------
# 枠の消化記録 (omcha-ops#179 A2)


def cmd_quota_exhausted(args) -> int:
    """403 (daily reports limit) に当たったことを記録する。

    枠の残数を取得側 (Ubersuggest) は教えてくれない (docs/ubersuggest.md)。
    枯渇は 403 を実見した Claude にしか分からないので、手動で記録する。
    """
    row = record_quota_event(pathlib.Path(args.quota), "exhausted",
                             date=args.date, note=args.note)
    print("quota-exhausted: %s を枯渇として記録した" % row["date"])
    return 0


def cmd_quota_status(args) -> int:
    """今日 (既定) の枠の消化状況を1コマンドで出す。"""
    date = args.date or quota_date()
    rows = read_jsonl(pathlib.Path(args.quota))
    s = summarize_quota(rows, date)
    # **枯渇した日は残り 0。** 403 で失敗した呼び出しは `results` に入らないので
    # `used` に数えられず、`limit - used` だけで出すと「残り 70」のように
    # 実際には無い枠が残っているかのような数字になる (omcha-ops#182 指摘3)。
    # R2-5 の役目は「今日まだ枠が残っているか」なので、ここが一番肝心な数字。
    remaining = 0 if s["exhausted"] else max(0, args.limit - s["used"])
    origin_detail = (" ".join("%s=%d" % (k, v)
                              for k, v in sorted(s["by_origin"].items()))
                     or "なし")
    print("%s: 使用 %d/%d (残り %d) 内訳 %s / 枯渇: %s"
          % (date, s["used"], args.limit, remaining, origin_detail,
             "はい" if s["exhausted"] else "いいえ"))
    return 0


def cmd_quota_report(args) -> int:
    """過去 N 日ぶんの消化率を出す。行が無い日は「0件」として扱う。"""
    end = args.end_date or quota_date()
    end_d = datetime.date.fromisoformat(end)
    rows = read_jsonl(pathlib.Path(args.quota))
    total_used = 0
    exhausted_days = 0
    for i in range(args.days - 1, -1, -1):
        d = (end_d - datetime.timedelta(days=i)).isoformat()
        s = summarize_quota(rows, d)
        total_used += s["used"]
        if s["exhausted"]:
            exhausted_days += 1
        origin_detail = (" ".join("%s=%d" % (k, v)
                                  for k, v in sorted(s["by_origin"].items()))
                         or "-")
        print("%s  used=%3d/%d  %-20s%s"
              % (d, s["used"], args.limit, origin_detail,
                 "  枯渇" if s["exhausted"] else ""))
    capacity = args.days * args.limit
    rate = (total_used / capacity * 100) if capacity else 0.0
    print("---")
    print("%d日間 消化率 %.1f%% (%d/%d) / 枯渇 %d日"
          % (args.days, rate, total_used, capacity, exhausted_days))
    return 0


# --------------------------------------------------------------------------


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="キーワード台帳 (omcha-ops#97)")
    ap.add_argument("--external", default=DEFAULT_EXTERNAL)
    ap.add_argument("--assign", default=DEFAULT_ASSIGN)
    ap.add_argument("--quota", default=DEFAULT_QUOTA)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("todo", help="まだ取っていない語を出す")
    p.add_argument("src", help="1行1語のテキスト (## がブロック見出し)")
    p.add_argument("--loc-id", type=int, default=DEFAULT_LOC_ID)
    p.add_argument("--language", default=DEFAULT_LANGUAGE)
    p.add_argument("--refresh-stale", action="store_true",
                   help="取得済みでも --stale-days を超えていれば再取得の対象にする")
    p.add_argument("--stale-days", type=int, default=DEFAULT_STALE_DAYS)
    p.set_defaults(func=cmd_todo)

    p = sub.add_parser("merge", help="MCP の返り値を追記する")
    p.add_argument("src", help="batch.json")
    p.add_argument("--refresh", action="store_true",
                   help="既にある語も追記する (再取得。上書きではない)")
    p.add_argument("--origin", default="unknown", choices=QUOTA_ORIGINS,
                   help="この batch の由来。予約 (queue.d/) だけなら queue、"
                        "台帳の裾だけなら tail。混在バッチは unknown のまま "
                        "(--reserved-only / refetch-queue を分けて呼べば混ざらない)")
    p.set_defaults(func=cmd_merge)

    p = sub.add_parser("next",
                       help="今日の100語 (予約が先・台帳の裾は後)")
    p.add_argument("--limit", type=int, default=100,
                   help="1 日の枠。既定 100 (Ubersuggest tier0 の日次上限)")
    p.add_argument("--queue-dir", default=DEFAULT_QUEUE_DIR)
    p.add_argument("--reserved-only", action="store_true",
                   help="予約だけを出す (既定と同じ。意図の明示用)")
    p.add_argument("--include-tail", action="store_true",
                   help="予約で枠が余ったとき台帳の裾で埋める (既定は埋めない)")
    p.add_argument("--screen", default=DEFAULT_SCREEN,
                   help="選別の記録 (screen.jsonl)。state=no_data の語は出さない")
    p.add_argument("--desk", default=DEFAULT_DESK,
                   help="窓口の記録 (desk.jsonl)。月ごとの数まである語は新記事と種の予約から出さない")
    p.add_argument("--screen-api", default=DEFAULT_SCREEN_API,
                   help="種の語を API で測った記録 (screen_api.jsonl)。月ごとの数まである語は種の予約から出さない")
    p.add_argument("--screen-no-data-days", type=int,
                   default=DEFAULT_SCREEN_NO_DATA_DAYS,
                   help="no_data の語を出さない日数 (omcha-ops の SCREEN_NO_DATA_DAYS と揃える)")
    p.add_argument("--loc-id", type=int, default=DEFAULT_LOC_ID)
    p.add_argument("--language", default=DEFAULT_LANGUAGE)
    p.add_argument("--refresh-stale", action="store_true")
    p.add_argument("--stale-days", type=int, default=DEFAULT_STALE_DAYS)
    p.add_argument("--source", default="csv:competitor-export")
    p.add_argument("--wp-demand", default="../amazon-navi-brain/demand/wp_demand.jsonl")
    p.add_argument("--keep-list", default=None)
    p.add_argument("--guard-pos-max", type=float, default=3.0)
    p.add_argument("--guard-min-clicks", type=float, default=100.0)
    p.set_defaults(func=cmd_next)

    p = sub.add_parser("refetch-queue",
                       help="取り直しの今日のぶんを優先順に出す (1日100レポート制限)")
    p.add_argument("--limit", type=int, default=100,
                   help="1 日の上限。既定 100 = Ubersuggest の日次レポート枠")
    p.add_argument("--source", default="csv:competitor-export",
                   help="対象の source。空文字で全件")
    p.add_argument("--wp-demand", default="../amazon-navi-brain/demand/wp_demand.jsonl",
                   help="WP 既得語の判定に使うブリッジ")
    p.add_argument("--keep-list", default=None,
                   help="この語リストに載っているものだけに絞る "
                        "(navi の data/demand_keywords.json か 1行1語のテキスト)")
    p.add_argument("--guard-pos-max", type=float, default=3.0)
    p.add_argument("--guard-min-clicks", type=float, default=100.0)
    p.set_defaults(func=cmd_refetch_queue)

    p = sub.add_parser("import-cache", help="omcha-ops の cache.jsonl を移行する")
    p.add_argument("--src", default="data/ubersuggest/cache.jsonl")
    p.add_argument("--fetched-at", default=None)
    p.set_defaults(func=cmd_import_cache)

    p = sub.add_parser("import-navi", help="navi の ubersuggest_demand.json を移行する")
    p.add_argument("--src", required=True)
    p.add_argument("--block", default="navi-competitor-2026-08")
    p.set_defaults(func=cmd_import_navi)

    p = sub.add_parser("assign", help="語をどちらのサイトが担当するか記録する")
    p.add_argument("keyword")
    p.add_argument("--site", required=True, choices=SITES)
    p.add_argument("--role", default="primary", choices=ROLES)
    p.add_argument("--url", default=None)
    p.add_argument("--issue", default=None)
    p.add_argument("--note", default=None)
    p.add_argument("--decided-at", default=None)
    p.set_defaults(func=cmd_assign)

    p = sub.add_parser("stats", help="件数と内訳")
    p.set_defaults(func=cmd_stats)

    p = sub.add_parser("report", help="衝突・鮮度・未測定")
    p.add_argument("--stale-days", type=int, default=DEFAULT_STALE_DAYS)
    p.add_argument("--limit", type=int, default=30)
    p.set_defaults(func=cmd_report)

    p = sub.add_parser("quota-exhausted",
                       help="日次レポート枠の 403 (枯渇) を記録する")
    p.add_argument("--date", default=None,
                   help="対象日 (UTC暦日, 既定は今日)。過去分の訂正にも使う")
    p.add_argument("--note", default=None)
    p.set_defaults(func=cmd_quota_exhausted)

    p = sub.add_parser("quota-status",
                       help="今日まだ枠が残っているかを1コマンドで出す")
    p.add_argument("--date", default=None, help="既定は今日 (UTC暦日)")
    p.add_argument("--limit", type=int, default=DEFAULT_DAILY_LIMIT)
    p.set_defaults(func=cmd_quota_status)

    p = sub.add_parser("quota-report", help="過去N日の消化率")
    p.add_argument("--days", type=int, default=30)
    p.add_argument("--end-date", default=None, help="既定は今日 (UTC暦日)")
    p.add_argument("--limit", type=int, default=DEFAULT_DAILY_LIMIT)
    p.set_defaults(func=cmd_quota_report)

    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
