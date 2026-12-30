#!/usr/bin/env python3
"""公開済み記事の出典ドメインが、別物 (賭博・駐車ページ) に入れ替わっていないかを見る (muse-inbox#8)。

個人ブログのドメインは失効・売却されると、同じ URL が賭博サイトや「このドメインは販売中」の
ページになる (2026-12-10: koha9.com が韓国語のスポーツ賭博の案内、minimeis.jp が売り物ページ)。
今までの点検 (check_third_party_links) は書く前の候補の 404・DNS 切れしか見ておらず、
記事に載った後の出典の中身は誰も見ていなかった。

やること:
- data/articles/*.json の sources から、非販売の第三者の host を集める (SNS・大きな投稿サービスは除く。
  ドメインごと乗っ取られることが無い)
- host ごとに、記事が引いている URL を 1 つだけ開く
- 次のどれかに当たれば「入れ替わり」と判定する。判定は 2026-12-10 の全 host (約 1,900) の実測で
  誤検知が 0 になる形に絞ってある (本文のキーワード判定は、コメント欄のスパムや "Essex" の sex で
  当たるので使わない):
    - ドメインの売り物ページの決まり文句 ("This domain is for sale" 等)
    - <title> に賭博の語 (토토・카지노・casino・オンラインカジノ 等)
    - 本文がハングルかタイ文字の主体 (日本語のかなより多く 200 字以上)。.kr / .th のドメインは除く
      (タイ文字は muse-inbox#10: pompkins.com がタイの飲食店向けサービスに入れ替わっていた)
- 判定に当たった host と、source_sites.HIJACKED_HOSTS に載っているのにまだ記事が引いている host と、
  実在しない出典 (source_sites.is_placeholder: example.com・dummy の path 等。muse-inbox#9) を
  一覧にして終了コード 1 (run が赤になり通知が届く)。直し方は HIJACKED_HOSTS に足して、
  記事から出典と、それを引いた本文を外す (品質ゲートが同じ一覧で落とす)
- DNS で引けない host は「失効して誰かが取り直す前」の候補として一覧に出すだけ (赤にしない)

public リポジトリなので、出すのは host・URL・記事のファイル名・判定の種類だけ (本文は出さない)。

usage::

    python scripts/check_article_source_hijack.py               # 全 host
    python scripts/check_article_source_hijack.py --dry-run     # 開かずに host 数だけ
    python scripts/check_article_source_hijack.py --host koha9.com
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import html
import json
import os
import pathlib
import re
import socket
import sys
import urllib.error
import urllib.parse
import urllib.request
import zlib
from collections import defaultdict

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import score_per_asin_info as sc  # noqa: E402
import source_pages  # noqa: E402
import source_sites  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[1]

# 記事が大量に引く投稿サービス・大手。ドメインごと入れ替わることは無いので開かない
PLATFORM_SITES = frozenset({
    "ameblo.jp", "note.com", "wikipedia.org", "google.com", "prtimes.jp", "kakaku.com",
    "omcha.jp", "my-best.com", "yahoo.co.jp", "pinterest.com", "lemon8-app.com",
    "livedoor.com", "livedoor.jp", "hatena.ne.jp", "fc2.com", "goo.ne.jp", "excite.co.jp",
})

PARKED_RE = re.compile(
    r"this domain (?:name )?(?:is|may be) for sale|buy this domain|domain is parked"
    r"|このドメインは(?:販売|売却|購入)|このドメインを購入|ドメインは販売中",
    re.IGNORECASE)
GAMBLING_TITLE_RE = re.compile(
    r"토토|카지노|바카라|먹튀|casino|baccarat|sportsbook|slot gacor|judi|togel"
    r"|オンラインカジノ|ブックメーカー|カジノ",
    re.IGNORECASE)
HANGUL_RE = re.compile(r"[가-힣]")
THAI_RE = re.compile(r"[\u0e00-\u0e7f]")
# (文字の正規表現, その国のドメインの末尾)。その国のサイトなら外国語が主体でも正常
FOREIGN_SCRIPTS = ((HANGUL_RE, ".kr"), (THAI_RE, ".th"))
KANA_RE = re.compile(r"[぀-ヿ]")
TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
HANGUL_MIN = 200


def collect(articles_dir: pathlib.Path) -> dict[str, dict]:
    """host → {"urls": [...], "articles": set(...)} (非販売の第三者だけ)。"""
    hosts: dict[str, dict] = defaultdict(lambda: {"urls": [], "articles": set()})
    for path in sorted(articles_dir.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        sources = data.get("sources") if isinstance(data, dict) else None
        for src in sources if isinstance(sources, list) else []:
            if not isinstance(src, dict):
                continue
            url = str(src.get("url") or "")
            if not url.startswith(("http://", "https://")) or sc.is_search_result_url(url):
                continue
            if source_sites.is_placeholder(url):
                continue  # 実在しない出典は開かない (collect_placeholders が拾う)
            host = source_sites.host_of(url)
            if not host or source_sites.is_sns(host):
                continue
            if source_sites.registered_domain(host) in PLATFORM_SITES:
                continue
            # 入れ替わり済みの host は host_kind が unrelated を返すので、先に拾う
            if not source_sites.is_hijacked(host) and sc.host_kind(host, url) != "third_party":
                continue
            entry = hosts[host]
            if url not in entry["urls"]:
                entry["urls"].append(url)
            entry["articles"].add(path.name)
    return dict(hosts)


def collect_placeholders(articles_dir: pathlib.Path) -> list[dict]:
    """実在しない出典 (source_sites.is_placeholder) を URL ごとに [{"url", "articles"}]。開かずに分かる。"""
    found: dict[str, set] = defaultdict(set)
    for path in sorted(articles_dir.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        sources = data.get("sources") if isinstance(data, dict) else None
        for src in sources if isinstance(sources, list) else []:
            url = str(src.get("url") or "") if isinstance(src, dict) else ""
            if url.startswith(("http://", "https://")) and source_sites.is_placeholder(url):
                found[url].add(path.name)
    return [{"url": u, "articles": sorted(a)} for u, a in sorted(found.items())]


def classify(host: str, title: str, text: str) -> str | None:
    """入れ替わりの種類 ("parked" / "gambling" / "foreign_script") か None。"""
    if PARKED_RE.search(title) or PARKED_RE.search(text[:5000]):
        return "parked"
    if GAMBLING_TITLE_RE.search(title):
        return "gambling"
    kana = None
    for script_re, own_tld in FOREIGN_SCRIPTS:
        n = len(script_re.findall(text))
        if n < HANGUL_MIN or host.endswith(own_tld):
            continue
        if kana is None:
            kana = len(KANA_RE.findall(text))
        if n > kana:
            return "foreign_script"
    return None


def fetch(url: str, timeout: float) -> tuple[str, str, str]:
    """(status, title, text)。status は ok / dead / unknown (source_pages と同じ分け方)。"""
    try:
        req = urllib.request.Request(
            url, headers={"User-Agent": source_pages._UA, "Accept-Language": "ja,en;q=0.5"})
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 — 記事が引いている URL
            ct = (r.headers.get("Content-Type") or "").lower()
            if ct and "html" not in ct and "text" not in ct:
                return "ok", "", ""
            raw = r.read(source_pages.MAX_BYTES)
            if (r.headers.get("Content-Encoding") or "").lower() == "gzip":
                # 展開後の大きさにも上限を付ける (極端に圧縮された応答でメモリを食わない)
                raw = zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(raw, source_pages.MAX_BYTES)
            body = source_pages._decode(raw, r.headers.get_content_charset())
    except urllib.error.HTTPError as e:
        # 404 の本文が売り物ページのこともあるが、ここでは数えない (リンク切れは別の点検)
        return ("dead" if e.code in source_pages.DEAD_HTTP else "unknown"), "", ""
    except Exception as e:  # noqa: BLE001 — 取得の失敗はすべて状態に倒す
        return source_pages.classify_exception(e), "", ""
    m = TITLE_RE.search(body)
    title = re.sub(r"\s+", " ", html.unescape(m.group(1))).strip() if m else ""
    return "ok", title, source_pages.html_to_text(body)


def check_host(host: str, entry: dict, timeout: float) -> dict:
    url = sorted(entry["urls"])[0]
    status, title, text = fetch(url, timeout)
    row = {"host": host, "url": url, "status": status,
           "articles": sorted(entry["articles"]), "kind": None}
    if status == "ok":
        row["kind"] = classify(host, title, text)
    elif status == "dead":
        try:
            socket.getaddrinfo(urllib.parse.urlsplit(url).hostname or host, 443)
        except socket.gaierror:
            row["dns_dead"] = True
    return row


def render(flagged: list[dict], listed_still_cited: list[dict], dns_dead: list[dict],
           checked: int, placeholders: list[dict] | None = None) -> str:
    lines = [f"## 記事の出典ドメインの入れ替わり点検 (muse-inbox#8)", "",
             f"開いた host: {checked}", ""]
    if flagged:
        lines += ["### 入れ替わりの疑い (source_sites.HIJACKED_HOSTS に未登録)", ""]
        for r in flagged:
            lines.append(f"- `{r['host']}` ({r['kind']}) {r['url']} — 記事 {len(r['articles'])} 本: "
                         + ", ".join(r["articles"][:10]))
        lines.append("")
    if listed_still_cited:
        lines += ["### HIJACKED_HOSTS に載っているのに、まだ出典にしている記事", ""]
        for r in listed_still_cited:
            lines.append(f"- `{r['host']}` — " + ", ".join(r["articles"][:10]))
        lines.append("")
    if placeholders:
        lines += ["### 実在しない出典 (予約ドメイン・dummy/mock の URL。外して本文を出典に合わせる)", ""]
        for r in placeholders:
            lines.append(f"- {r['url']} — " + ", ".join(r["articles"][:10]))
        lines.append("")
    if dns_dead:
        lines += ["### DNS で引けない host (失効の疑い。誰かが取り直すと入れ替わる。赤にはしない)", ""]
        for r in dns_dead:
            lines.append(f"- `{r['host']}` — 記事 {len(r['articles'])} 本")
        lines.append("")
    if not (flagged or listed_still_cited or placeholders):
        lines.append("入れ替わりの疑いは無し。")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--articles", default=str(ROOT / "data" / "articles"))
    ap.add_argument("--host", action="append", help="この host だけ見る (複数可)")
    ap.add_argument("--workers", type=int, default=16)
    ap.add_argument("--timeout", type=float, default=10.0)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    hosts = collect(pathlib.Path(args.articles))
    placeholders = [] if args.host else collect_placeholders(pathlib.Path(args.articles))
    if args.host:
        hosts = {h: e for h, e in hosts.items() if h in set(args.host)}
    print(f"[source_hijack] hosts={len(hosts)}", file=sys.stderr)
    if args.dry_run:
        return 0

    listed_still_cited = [{"host": h, "articles": sorted(e["articles"])}
                          for h, e in sorted(hosts.items()) if source_sites.is_hijacked(h)]
    to_open = {h: e for h, e in hosts.items() if not source_sites.is_hijacked(h)}
    rows: list[dict] = []
    with cf.ThreadPoolExecutor(max(1, args.workers)) as ex:
        futs = [ex.submit(check_host, h, e, args.timeout) for h, e in to_open.items()]
        for f in cf.as_completed(futs):
            rows.append(f.result())
    rows.sort(key=lambda r: r["host"])
    flagged = [r for r in rows if r["kind"]]
    dns_dead = [r for r in rows if r.get("dns_dead")]
    counts = defaultdict(int)
    for r in rows:
        counts[r["status"]] += 1
    print(f"[source_hijack] opened={len(rows)} " + " ".join(f"{k}={v}" for k, v in sorted(counts.items()))
          + f" flagged={len(flagged)} listed_still_cited={len(listed_still_cited)}"
          f" placeholders={len(placeholders)} dns_dead={len(dns_dead)}",
          file=sys.stderr)

    report = render(flagged, listed_still_cited, dns_dead, len(rows), placeholders)
    print(report)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(report)
    if len(rows) >= 20 and not counts["ok"]:
        print(f"::error::{len(rows)} 件を開いて 1 件も読めなかった (通信の障害か、取得元が弾かれている)。点検できていない")
        return 1
    if flagged or listed_still_cited or placeholders:
        for r in flagged:
            print(f"::error::出典ドメインの入れ替わりの疑い: {r['host']} ({r['kind']}) — 記事 {len(r['articles'])} 本")
        for r in listed_still_cited:
            print(f"::error::HIJACKED_HOSTS の {r['host']} をまだ出典にしている記事がある — {len(r['articles'])} 本")
        for r in placeholders:
            print(f"::error::実在しない出典: {r['url']} — 記事 {len(r['articles'])} 本")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
