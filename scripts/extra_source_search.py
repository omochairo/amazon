#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""出典が足りない商品を、別の検索 API (Exa → Keenable) で探し直す (記事レーン用)。

事前収集 (34-third-party-sources の Tavily) で非販売の出典が要るサイト数に届かない商品だけを、
K8 の記事レーン (writer_lane.py) が 1 回だけ検索し直す。先に Exa、まだ足りなければ Keenable。
見つけたページは今までと同じ事前チェック (本文を開いて商品を特定できるか) に掛け、
**通った URL だけ**を記事レーンの state_dir (リポジトリの外) のファイルに持つ。

- 検索結果はこの public リポジトリに置かない。プロンプトを組む build_jules_prompt は、環境変数
  EXTRA_SOURCES_FILE が指すファイルからだけ読む。出典の状態 (data/source_status.json) にも
  ここで見つけた URL は書かない (writer_lane.known_targets)
- Exa は API キーが要る (EXA_KEY_FILE が指すファイルの EXA_API_KEY=...)。キーが無い・
  月の上限に届いた・エラーのときは Keenable だけで続ける。Keenable はキー無しで使う
- 検索が落ちても記事レーンは止めない。結果が今までどおりになるだけ
- キー・応答の本文は、例外の文やログに出さない
"""
from __future__ import annotations

import datetime as dt
import http.client
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

SOURCES_NAME = "extra_sources.json"
USAGE_NAME = "extra_search_usage.json"
SOURCES_ENV = "EXTRA_SOURCES_FILE"
EXA_KEY_ENV = "EXA_KEY_FILE"

EXA_URL = "https://api.exa.ai/search"
KEENABLE_URL = "https://api.keenable.ai/v1/search/public"
RESULTS = 10          # Exa は 10 件までが 1 回の基本料金
OPEN_MAX = 8          # 1 社の結果から開くページ数 (事前収集の候補と同じ)
KEEP_MAX = 5          # 1 商品に持っておく URL の数
TIMEOUT_S = 20
RETRY_DAYS = 90       # 同じ商品を同じ社で引き直すまでの日数
RETRY_NEW_DAYS = 14   # 新発売 (waiting_new) は後からページが増えるので短く
EXA_MONTH_MAX = 1300  # 無料の枠 (月 $10・1,000 回 $7) に収まる回数
FAIL_LIMIT = 3        # 続けて失敗したら、その回はその社を使わない
OBJECTIVE = "この商品を紹介・解説・レビューしている日本語のページ。通販の商品ページ・価格比較・商品一覧は除く。"


class SearchError(Exception):
    """検索 API の失敗。fatal ならその回はもう呼ばない (認証・残高・回数制限)。"""

    def __init__(self, reason, fatal=False):
        super().__init__(reason)
        self.reason = reason
        self.fatal = fatal


def read_key(path, name="EXA_API_KEY"):
    """env 形式のファイルからキーを読む。無ければ空文字。"""
    try:
        text = Path(path).read_text(encoding="utf-8-sig") if path else ""
    except (OSError, UnicodeDecodeError):
        return ""
    for line in text.splitlines():
        k, sep, v = line.strip().partition("=")
        if sep and k.replace("export ", "").strip() == name:
            return v.strip().strip("\"'")
    return ""


def post_json(url, body, headers):
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST")
    for k, v in dict(headers, **{"Content-Type": "application/json", "User-Agent": "search-client/1.0"}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:  # noqa: S310 — 固定の https
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        # 応答の本文は出さない (要求の内容が写っていることがある)
        raise SearchError(f"http_{e.code}", fatal=e.code in (401, 402, 403, 429)) from None
    except (OSError, ValueError, http.client.HTTPException) as e:
        raise SearchError(type(e).__name__) from None


def _rows(data):
    out = []
    for r in (data.get("results") or []) if isinstance(data, dict) else []:
        if isinstance(r, dict) and isinstance(r.get("url"), str):
            out.append((r["url"], str(r.get("title") or "").strip()))
    return out


def exa_search(query, key, post=post_json):
    return _rows(post(EXA_URL, {"query": query + " レビュー", "objective": OBJECTIVE, "type": "auto",
                                "numResults": RESULTS, "userLocation": "JP"}, {"x-api-key": key}))


def keenable_search(query, post=post_json):
    # disable_cards: Keenable が自分で作る価格のまとめ (Web のページではない) を混ぜない
    return _rows(post(KEENABLE_URL, {"query": query, "max_results": RESULTS, "snippet_max_length": 180,
                                     "disable_cards": True}, {"X-Keenable-Title": "search-client"}))


def load(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8")) if path else {}
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save(path, data):
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


_cache = (None, {})


def saved_sources(asin, path=None):
    """この商品に見つけてある [(URL, 題)]。build_jules_prompt.source_candidates が候補に足す。"""
    global _cache
    path = path or os.environ.get(SOURCES_ENV)
    if not path:
        return []
    try:
        st = os.stat(path)
    except OSError:
        return []
    sig = (str(path), st.st_mtime_ns, st.st_size)
    if _cache[0] != sig:
        _cache = (sig, load(path))
    row = _cache[1].get(asin)
    return [(s["url"], s.get("title") or "") for s in (row.get("sources") or [] if isinstance(row, dict) else [])
            if isinstance(s, dict) and s.get("url")]


def query_for(asin):
    """事前収集と同じ検索語。商品名が無ければ空文字。"""
    import build_jules_prompt as bjp
    import fetch_third_party_sources as ftp
    try:
        title = bjp._amazon_item(asin).get("title") or ""
    except (SystemExit, OSError, ValueError):
        return ""
    return (ftp.extract_search_keyword(title) or "").strip() if title else ""


def pick_new(rows, known):
    """結果から開くページを選ぶ: 事前収集と同じ除外・1 サイト 1 件・今の候補に無いもの。"""
    import build_jules_prompt as bjp
    import fetch_third_party_sources as ftp
    known = {bjp._page_key(u) for u in known}
    hosts, out = set(), []
    for url, title in rows:
        try:
            host = ftp._host(url)
            if not host or host in hosts or bjp._page_key(url) in known or ftp._exclude_reason(url):
                continue
        except ValueError:  # 壊れた URL
            continue
        hosts.add(host)
        out.append((url, title))
        if len(out) >= OPEN_MAX:
            break
    return out


def _one_per_site(sources):
    """サイト (quality_gate と同じ数え方。SNS は全部で 1) ごとに先頭の 1 件、最大 KEEP_MAX 件。

    件数だけで切ると、同じサイトに数えられるページが枠を埋めて、要るサイト数を割ることがある。
    """
    import source_sites
    out = {}
    for s in sources:
        out.setdefault(source_sites.site_key(source_sites.host_of(s["url"])), s)
    return list(out.values())[:KEEP_MAX]


class Searcher:
    """1 回の実行の検索係。回数の上限・使えない社・検索済みの記録を持つ。"""

    def __init__(self, state_dir, limit, now, exa_key="", exa_month_max=EXA_MONTH_MAX, post=post_json,
                 sleep=time.sleep):
        self.path = Path(state_dir) / SOURCES_NAME
        self.usage_path = Path(state_dir) / USAGE_NAME
        self.left = max(0, int(limit))
        self.today = now.date()
        self.month = now.strftime("%Y-%m")
        self.exa_key = exa_key
        self.exa_month_max = exa_month_max
        self.post = post
        self.sleep = sleep
        self.store = load(self.path)
        self.fails = {}
        self.off = {} if exa_key else {"exa": "no_key"}

    def exa_used(self):
        try:
            return int(json.loads(self.usage_path.read_text(encoding="utf-8")).get(self.month) or 0)
        except FileNotFoundError:
            return 0
        except (OSError, TypeError, ValueError, AttributeError):
            return self.exa_month_max  # 記録が読めないときは使わない側に倒す

    def engines(self):
        if "exa" not in self.off and self.exa_used() >= self.exa_month_max:
            self.off["exa"] = "month_cap"
        return [e for e in ("exa", "keenable") if e not in self.off]

    def engines_due(self, asin, new_product=False):
        """この商品をまだ引いていない (か、間が空いた) 社。上限に届いたら空。"""
        if self.left <= 0:
            return []
        row = self.store.get(asin)
        dates = (row.get("engines") or {}) if isinstance(row, dict) else {}
        since = (self.today - dt.timedelta(days=RETRY_NEW_DAYS if new_product else RETRY_DAYS)).isoformat()
        return [e for e in self.engines() if str(dates.get(e) or "") <= since]

    def _call(self, engine, query):
        if engine == "exa":
            # 失敗しても課金されていることがあるので、呼ぶ前に数える
            used = load(self.usage_path)
            used[self.month] = self.exa_used() + 1
            _save(self.usage_path, used)
            return exa_search(query, self.exa_key, post=self.post)
        return keenable_search(query, post=self.post)

    def search(self, asin, known, check, new_product=False):
        """足りるまで Exa → Keenable の順に引く。

        check([(URL, 題)]) は開いて確かめ、(通った URL の集合, 足りたか) を返す。
        戻り値は {"engines": [...], "found": 通った数, "errors": {...}}。引けなければ None。
        """
        due = self.engines_due(asin, new_product)
        query = query_for(asin) if due else ""
        if not query:
            return None
        self.left -= 1
        known = set(known)
        row = self.store.get(asin) if isinstance(self.store.get(asin), dict) else {}
        dates, old, fresh = dict(row.get("engines") or {}), list(row.get("sources") or []), []
        done, errors, found = [], {}, 0
        for engine in due:
            try:
                rows = self._call(engine, query)
            except SearchError as e:
                errors[engine] = e.reason
                self.fails[engine] = self.fails.get(engine, 0) + 1
                if e.fatal or self.fails[engine] >= FAIL_LIMIT:
                    self.off[engine] = e.reason
                continue
            self.fails[engine] = 0
            done.append(engine)
            dates[engine] = self.today.isoformat()
            new = pick_new(rows, known)
            known.update(u for u, _ in new)
            passed, enough = check(new) if new else (set(), False)
            fresh += [{"url": u, "title": t[:120], "engine": engine} for u, t in new if u in passed]
            found += len(passed)
            if enough:
                break
        if done:
            # 今回見つけたページを先に残す。前からある分で枠や同じサイトの 1 件が埋まっていると、
            # 新しいページを見つけても捨てられ、書ける状態に戻れない
            self.store[asin] = {"engines": dates, "sources": _one_per_site(fresh + old)}
            _save(self.path, self.store)
        self.sleep(0.2)
        return {"engines": done, "found": found, "errors": errors}


def searcher_from_env(state_dir, limit, now):
    """記事レーンが使う検索係。limit が 0 なら None (検索しない)。"""
    if limit <= 0:
        return None
    return Searcher(state_dir, limit, now, exa_key=read_key(os.environ.get(EXA_KEY_ENV)))
