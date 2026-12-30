"""format_affiliate_click_report.py

scripts/fetch_ga4_affiliate_clicks.py が書き出した行 (JSONL) から、購入リンクの
クリックの週次の表 (Markdown) を作る (navi-brain#165 T6)。API は呼ばない。

出力は private の navi-brain の issue のコメントにだけ出す。public のリポジトリ・
Actions のログ・job summary には出さない (workflow 23 の冒頭を参照)。

表:
  (a) クリックの多いページ (上位 --top)
  (b) 押された位置 (slot × network)
  (c) ページ種類 × slot
  (d) 週ごとの推移 (直近 --trend-weeks 週。主要な slot 群と記事ページのクリック率)
  (e) 診断の流れ (diagnosis_start → diagnosis_complete → slot=diagnosis のクリック)
  (f) サイト内の移動 (nav_click の slot ごと。navi-brain#213)
  (g) トップの区画の到達 (home_section_view ÷ トップの page_view)
  (h) クリスマスページ (/xmas-age-N/) の押された位置と、ページごとの記事へ・店へ (navi-brain#214)
  (i) 家族で遊べるゲーム (/family-games/) の押された位置と、記事へ・店へ (navi-brain#216)
  (m) 体を動かす室内遊具 (/indoor-play/) の押された位置と、記事へ・店へ (navi-brain#218)
  (n) マグネットブロック (/magnet-blocks/) の押された位置と、記事へ・店へ (navi-brain#218)
  (k) 記事のセクション (H2) の到達と、購入クリックの直前のセクション (navi-brain#165 R0)
  (l) クリスマスページから直接進んだページでの購入クリック (navi-brain#169 対策 5。(h) の直後に出す)
  (p) 動画の再生 (video_play) のページ種類 × 位置
  (q) 家族で遊べるゲームを、どこから開いたか ((i) の直後に出す)
(o) 全ての国と日本の page_view・購入クリックの比較 (navi-brain#281。(a) の前に出す)

(o) 以外は日本からのアクセスだけで数える (絞るのは fetch 側)。

(a)〜(c)・(e)〜(h) は期間の終わりから --summary-days 日、(d) は取得した期間ぜんぶを
7 日ずつ区切る (期間の終わりにそろえる。7 日に満たない端の週は出さない)。
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys
from collections import defaultdict
from datetime import date, timedelta
from typing import Any, Iterable

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
CLICK_EVENT = "affiliate_click"
# 記事の冒頭・中盤・まとめの後・FAQ の後に購入ボタンの箱を置いた日 (#11672)
BUY_BOX_LAUNCH = date(2026, 11, 13)

# navi-brain#213: hugo/assets/js/nav_click.js が送るイベント (fetch 側の NAV_EVENTS と同じ)。
# 行は eventName を持つので、イベントの行と明示的に分ける (購入クリックに混ぜない)。
# video_play は hugo/assets/js/yt_inline.js が送る。
VIDEO_EVENT = "video_play"
NAV_EVENTS = ("nav_click", "home_section_view", VIDEO_EVENT)
VIDEO_SLOTS = (("article", "記事の関連動画 (2 本目以降)"), ("source", "出典の欄の動画"),
               ("compare", "比較ページの動画"))
# fetch 側の GAMES_REF_EVENT・EXTERNAL_REF・NO_REF と同じ。本物のイベントではなく、fetch が付ける印
GAMES_REF_EVENT = "page_view_games_ref"
EXTERNAL_REF = "external"
NO_REF = "none"
# navi-brain#165 R0: hugo/assets/js/article_section.js が送るイベント (fetch 側の ARTICLE_EVENTS と同じ)。
# 行は pagePath を持たない (記事全体で数える)。load_rows では nav の行に入れる。
ARTICLE_EVENTS = ("article_section_view", "article_click_section")
# navi-brain#169 対策 5: fetch 側の XMAS_REF_EVENT と同じ。本物のイベントではなく、fetch が付ける印
XMAS_REF_EVENT = "affiliate_click_from_xmas"
ARTICLE_SECTION_ROWS = 15  # (k) の到達の表に 1 行ずつ出す H2 の数。それより後ろは 1 行にまとめる
# トップの区画 (index.html の data-nav-section) の上からの並び。条件付きは再訪者のみ表示
HOME_SECTIONS = ("last-diagnosis", "spotlight", "xmas", "games", "characters", "new-arrivals",
                 "age-timeline", "latest", "score", "tags", "brands", "recently-viewed", "reco")
HOME_SECTIONS_CONDITIONAL = ("last-diagnosis", "recently-viewed", "reco")
# 時期だけ表示する区画と、その期間 (クリスマスは index.html の $xmasSeason、
# お正月に家族で遊ぶゲームは $oshogatsu。navi-brain#216)
HOME_SECTIONS_SEASONAL = {"xmas": "10/1〜12/25", "games": "12/1〜1/15"}
NAV_LAUNCH = "2026-11-25"
NAV_TOP = 30

# navi-brain#214: 作り直したクリスマス × 年齢ページ (hugo/layouts/partials/xmas_page.html・
# xmas_card.html) の slot。記事へは nav_click、店へは affiliate_click で飛ぶ。
XMAS_LAUNCH = "2026-11-26"
XMAS_NAV_SLOTS = (
    ("xmas-top3", "迷ったらこの 3 つ"),
    ("xmas-table", "比較表"),
    ("xmas-card-article", "カード → 記事"),
    ("xmas-card-open", "カードの「〜を見る」を開く"),
    ("xmas-gender-entry", "男の子・女の子のページへ"),
    ("xmas-school-grade", "学年別のページへ"),
    ("xmas-filter-diagnosis", "絞り込みから診断へ"),
)
XMAS_CTA_SLOTS = (("xmas-card-shop", "カード → 店"),)
# navi-brain#237 (#12529): おもちゃいろ本編の同じ年齢の記事へ (nav_click。行き先はサイトの外)
XMAS_OMCHA_SLOTS = (
    ("xmas-omcha-review", "本編へ（迷ったらこの 3 つの下）"),
    ("xmas-omcha-guide", "本編へ（選び方の基準）"),
)
# 記事 (レビュー) へ進む slot。xmas-card-open はページ内でたたみを開くだけなので入れない
XMAS_TO_ARTICLE = ("xmas-top3", "xmas-table", "xmas-card-article")
# 年齢 (/xmas-age-N/)・男の子/女の子 (-boy/-girl)・学年 (/xmas-grade-low/) (#214 第 2 弾)。まとめ /xmas/ は購入リンクが無いので入れない
_XMAS_PATH_RE = re.compile(r"^/xmas-(?:age-(\d+)(?:-(boy|girl))?|grade-(low|mid|high))/$")


def _xmas_page_order(path: str) -> tuple[int, int]:
    """ページごとの表の並び: 年齢順、同じ年齢は男女共通 → 男の子 → 女の子、小学生のまとめ → 学年。"""
    m = _XMAS_PATH_RE.match(path)
    if m.group(3):
        return (6, ("low", "mid", "high").index(m.group(3)) + 1)
    return (int(m.group(1)), {"boy": 1, "girl": 2}.get(m.group(2) or "", 0))

# navi-brain#216: 家族で遊べるゲーム (年齢別)。hugo/layouts/partials/family_games_page.html・
# games_oshogatsu.html・xmas_card.html (slot の頭を games にして共用) の slot
GAMES_PATH = "/family-games/"
GAMES_NAV_SLOTS = (
    ("games-top3", "迷ったらこの 3 つ"),
    ("games-table", "比較表"),
    ("games-card-article", "カード → 記事"),
    ("games-card-open", "カードの「〜を見る」を開く"),
    ("games-oshogatsu", "お正月遊びの一覧 → 記事"),
    ("games-oshogatsu-jump", "結論 → お正月遊びの一覧 (12/1〜1/15 だけ)"),
    ("games-hub", "年齢帯の下 → 同じ年齢の年齢別ランキング"),
)
GAMES_CTA_SLOTS = (("games-card-shop", "カード → 店"),)
GAMES_TO_ARTICLE = ("games-top3", "games-table", "games-card-article", "games-oshogatsu")

# navi-brain#218 T1: 体を動かす室内遊具。hugo/layouts/partials/indoor_play_page.html の slot
INDOOR_PATH = "/indoor-play/"
INDOOR_NAV_SLOTS = (
    ("indoor-table", "比較表"),
    ("indoor-card-article", "カード → 記事"),
    ("indoor-card-open", "カードの「〜を見る」を開く"),
)
INDOOR_CTA_SLOTS = (("indoor-card-shop", "カード → 店"),)
INDOOR_TO_ARTICLE = ("indoor-table", "indoor-card-article")

# navi-brain#218: マグネットブロック。hugo/layouts/partials/magnet_blocks_page.html の slot
MAGNET_PATH = "/magnet-blocks/"
MAGNET_NAV_SLOTS = (
    ("magnet-table", "比較表"),
    ("magnet-card-article", "カード → 記事"),
    ("magnet-card-open", "カードの「〜を見る」を開く"),
)
MAGNET_CTA_SLOTS = (("magnet-card-shop", "カード → 店"),)
MAGNET_TO_ARTICLE = ("magnet-table", "magnet-card-article")

NETWORKS = ("amazon", "rakuten", "yahoo")

PAGE_TYPES = ("記事", "ランキング", "予算別", "おトク", "値下げ", "診断", "年齢別",
              "クリスマス", "家族で遊べるゲーム", "室内遊具", "マグネットブロック", "誕生日", "シリーズ比較", "テーマ別", "タグ", "ブランド", "トップ", "その他")
_ARTICLE_RE = re.compile(r"^/products/([a-z0-9]{10})/", re.IGNORECASE)

SLOT_GROUPS = ("記事の購入ボタン", "在庫表", "価格カード", "追従バー", "特集・一覧", "その他")


# ---------------------------------------------------------------- 分類

def page_type(path: str) -> str:
    """pagePath からページの種類を決める (URL は hugo/content/ と config.toml による)。"""
    p = path or ""
    if p == "/":
        return "トップ"
    if _ARTICLE_RE.match(p):
        return "記事"
    first = p.strip("/").split("/", 1)[0]
    if first == "ranking":
        return "ランキング"
    if first == "cospa":
        return "予算別"
    if first == "deals":
        return "おトク"
    if first == "price":
        return "値下げ"
    if first == "diagnosis":
        return "診断"
    if re.fullmatch(r"toys-age-\d+", first):
        return "年齢別"
    if first == "xmas" or first.startswith("xmas-"):  # navi-brain#166 F10・#214 第 2 弾
        return "クリスマス"
    if first == "family-games":  # navi-brain#216
        return "家族で遊べるゲーム"
    if first == "indoor-play":  # navi-brain#218 T1
        return "室内遊具"
    if first == "magnet-blocks":  # navi-brain#218
        return "マグネットブロック"
    if re.fullmatch(r"birthday-age-\d+", first):
        return "誕生日"
    if first.endswith("-hikaku"):  # navi-brain#211 (dreamswitch-hikaku・kotobazukan-hikaku)
        return "シリーズ比較"
    if first.endswith("-toys"):
        return "テーマ別"
    if first == "tags":
        return "タグ"
    if first == "brands":
        return "ブランド"
    return "その他"


def slot_group(slot: str) -> str:
    """slot を推移の表の群にまとめる。

    buy-box は購入ボタンの箱の class から推測した slot (affiliate_click.js の
    後方互換)。記事の購入ボタンに入れる。
    """
    s = slot or ""
    if s.startswith("buy-"):
        return "記事の購入ボタン"
    if s in ("stock-table", "low-stock"):     # お店の表と、残りわずかの 1 行
        return "在庫表"
    if s.startswith("price-"):
        return "価格カード"
    if s == "sticky":
        return "追従バー"
    if s.startswith("list-card") or s.startswith("ranking") or s.startswith("xmas-") or s.startswith("games-") \
            or s.startswith(("indoor-", "magnet-", "cmp-")):
        return "特集・一覧"
    return "その他"


# ---------------------------------------------------------------- 読み込み

def load_rows(path: pathlib.Path) -> tuple[list[dict], list[dict], list[dict]]:
    """JSONL を読み、(クリックの行, イベントの行, サイト内の移動の行) に分ける。

    nav の行も eventName を持つので、NAV_EVENTS を先に見る (見ないと events に入る)。
    クリックの行は eventName を持たない。
    """
    clicks, events, nav = [], [], []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        if r.get("eventName") in NAV_EVENTS or r.get("eventName") in ARTICLE_EVENTS:
            nav.append(r)
        elif "eventName" in r:
            events.append(r)
        else:
            clicks.append(r)
    return clicks, events, nav


def _in(d: str, start: date, end: date) -> bool:
    try:
        x = date.fromisoformat(d)
    except (TypeError, ValueError):
        return False
    return start <= x <= end


def _is_iso_date(d) -> bool:
    try:
        date.fromisoformat(str(d))
    except (TypeError, ValueError):
        return False
    return True


def _sum(rows: Iterable[dict]) -> int:
    return sum(int(r.get("eventCount", 0)) for r in rows)


# ---------------------------------------------------------------- 名前

def _front_matter(text: str) -> dict[str, str]:
    if not text.startswith("---"):
        return {}
    end = text.find("\n---", 3)
    if end < 0:
        return {}
    out = {}
    for line in text[3:end].splitlines():
        m = re.match(r'''^(title|url):\s*["']?(.*?)["']?\s*$''', line)
        if m:
            out[m.group(1)] = m.group(2)
    return out


def build_name_lookup(repo_root: pathlib.Path):
    """pagePath → 表示名 の関数を返す。引けなければ None。

    記事は data/articles/ の最新の本文の商品名、無ければ data/products/ の商品名。
    固定ページは hugo/content/*.md の title。読むのは表に出る行の分だけ。
    """
    pages: dict[str, str] = {}
    content = repo_root / "hugo" / "content"
    if content.is_dir():
        # 直下の *.md と、section の _index.md (例: price/_index.md → /price/)
        for md in list(content.glob("*.md")) + list(content.glob("*/_index.md")):
            try:
                fm = _front_matter(md.read_text(encoding="utf-8"))
            except OSError:
                continue
            title = fm.get("title")
            if not title:
                continue
            stem = md.parent.name if md.name == "_index.md" else md.stem
            url = fm.get("url") or f"/{stem}/"
            pages[url] = title
    articles = repo_root / "data" / "articles"
    products = repo_root / "data" / "products"

    def lookup(path: str) -> str | None:
        m = _ARTICLE_RE.match(path or "")
        if not m:
            return pages.get(path)
        asin = m.group(1).upper()
        bodies = sorted(f for f in articles.glob(f"*-{asin}.json")) if articles.is_dir() else []
        for f in reversed(bodies):
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            name = (d.get("product") or {}).get("name") or d.get("title")
            if name:
                return name
        pf = products / f"{asin}.json"
        if pf.is_file():
            try:
                d = json.loads(pf.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return None
            return d.get("title") or d.get("name")
        return None

    return lookup


# ---------------------------------------------------------------- 表

def _cell(text: Any) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def _rate(num: int, den: int) -> str:
    return f"{num / den * 100:.1f}%" if den else "—"


def _table(header: list[str], rows: list[list[Any]], align: str | None = None) -> list[str]:
    align = align or ("l" + "r" * (len(header) - 1))
    sep = ["---:" if a == "r" else "---" for a in align]
    out = ["| " + " | ".join(header) + " |", "| " + " | ".join(sep) + " |"]
    out += ["| " + " | ".join(_cell(c) for c in r) + " |" for r in rows]
    return out


def table_top_pages(clicks, events, top: int, name_of) -> list[str]:
    by_page: dict[str, int] = defaultdict(int)
    for r in clicks:
        by_page[r.get("pagePath", "")] += int(r.get("eventCount", 0))
    pv: dict[str, int] = defaultdict(int)
    for r in events:
        if r.get("eventName") == "page_view":
            pv[r.get("pagePath", "")] += int(r.get("eventCount", 0))
    ranked = sorted(by_page.items(), key=lambda kv: (-kv[1], kv[0]))[:top]
    if not ranked:
        return ["(クリックなし)"]
    rows = []
    for path, n in ranked:
        name = (name_of(path) if name_of else None) or "—"
        rows.append([f"`{path}`", name, page_type(path), n, pv.get(path, 0), _rate(n, pv.get(path, 0))])
    return _table(["ページ", "名前", "種類", "affiliate_click", "page_view", "クリック率"], rows,
                  align="lllrrr")


def table_slot_network(clicks) -> list[str]:
    grid: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    others: set[str] = set()
    for r in clicks:
        net = r.get("network", "")
        if net not in NETWORKS:
            others.add(net)
        grid[r.get("slot", "")][net] += int(r.get("eventCount", 0))
    if not grid:
        return ["(クリックなし)"]
    nets = list(NETWORKS) + sorted(others)
    rows = []
    for slot, cells in sorted(grid.items(), key=lambda kv: (-sum(kv[1].values()), kv[0])):
        rows.append([f"`{slot}`"] + [cells.get(n, 0) for n in nets] + [sum(cells.values())])
    totals = [sum(grid[s].get(n, 0) for s in grid) for n in nets]
    rows.append(["**計**"] + totals + [sum(totals)])
    return _table(["slot"] + nets + ["計"], rows)


def table_page_type_slot(clicks) -> list[str]:
    grid: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for r in clicks:
        grid[page_type(r.get("pagePath", ""))][r.get("slot", "")] += int(r.get("eventCount", 0))
    if not grid:
        return ["(クリックなし)"]
    rows = []
    for pt in PAGE_TYPES:
        if pt not in grid:
            continue
        total = sum(grid[pt].values())
        for slot, n in sorted(grid[pt].items(), key=lambda kv: (-kv[1], kv[0])):
            rows.append([pt, f"`{slot}`", n, _rate(n, total)])
    return _table(["ページ種類", "slot", "affiliate_click", "種類の中の割合"], rows, align="llrr")


def week_windows(start: date, end: date, weeks: int) -> list[tuple[date, date]]:
    """end にそろえた 7 日ずつの窓 (古い順)。start より前にはみ出す週は出さない。"""
    out = []
    for i in range(weeks):
        w_end = end - timedelta(days=7 * i)
        w_start = w_end - timedelta(days=6)
        if w_start < start:
            break
        out.append((w_start, w_end))
    return list(reversed(out))


def table_weekly(clicks, events, start: date, end: date, weeks: int) -> list[str]:
    wins = week_windows(start, end, weeks)
    if not wins:
        return ["(7 日に満たないため推移なし)"]
    rows = []
    for ws, we in wins:
        groups = {g: 0 for g in SLOT_GROUPS}
        article_clicks = 0
        for r in clicks:
            if not _in(r.get("date"), ws, we):
                continue
            n = int(r.get("eventCount", 0))
            groups[slot_group(r.get("slot", ""))] += n
            if page_type(r.get("pagePath", "")) == "記事":
                article_clicks += n
        article_pv = _sum(r for r in events
                          if r.get("eventName") == "page_view" and _in(r.get("date"), ws, we)
                          and page_type(r.get("pagePath", "")) == "記事")
        label = f"{ws:%m-%d}〜{we:%m-%d}"
        if ws <= BUY_BOX_LAUNCH <= we:
            label += " ※"
        rows.append([label] + [groups[g] for g in SLOT_GROUPS] + [sum(groups.values()),
                     article_clicks, article_pv, _rate(article_clicks, article_pv)])
    return _table(["週"] + list(SLOT_GROUPS) + ["計", "記事のクリック", "記事の page_view",
                                                 "記事のクリック率"], rows)


def table_diagnosis(clicks, events) -> list[str]:
    def ev(name):
        return _sum(r for r in events if r.get("eventName") == name
                    and page_type(r.get("pagePath", "")) == "診断")
    start = ev("diagnosis_start")
    complete = ev("diagnosis_complete")
    # navi-brain#169 対策 4: 共有リンク・前回の診断・答え直しで開いた結果は、完了と分けて送る
    reopen = ev("diagnosis_result_view")
    click = _sum(r for r in clicks if r.get("slot") == "diagnosis"
                 and page_type(r.get("pagePath", "")) == "診断")
    rows = [["diagnosis_start", start, "—"],
            ["diagnosis_complete", complete, _rate(complete, start)],
            ["diagnosis_result_view (開き直し・答え直し)", reopen, "(別枠)"],
            ["affiliate_click (slot=diagnosis)", click, _rate(click, complete + reopen)]]
    return _table(["段", "件数", "前の段からの割合"], rows, align="lrr") + [
        "", "完了は開始と対になる分だけ。共有リンク・前回の診断で開いた結果と、完了後の答え直しは"
        " diagnosis_result_view に分けた。購入クリックの割合の分母 = 完了 + 開き直し（結果を表示した回数）。"
        "分ける前 (2026-12 中旬より前) の期間は、完了に開き直しも入っている"]


def _type_breakdown(counts: dict[str, int], top: int = 3) -> str:
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], PAGE_TYPES.index(kv[0])))[:top]
    return "・".join(f"{t} {n}" for t, n in ranked)


def table_nav_click(nav, top: int = NAV_TOP) -> list[str]:
    by_slot: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for r in nav:
        if r.get("eventName") != "nav_click":
            continue
        by_slot[r.get("slot", "")][page_type(r.get("pagePath", ""))] += int(r.get("eventCount", 0))
    if not by_slot:
        return ["(nav_click なし)"]
    ranked = sorted(by_slot.items(), key=lambda kv: (-sum(kv[1].values()), kv[0]))[:top]
    rows = [[f"`{slot}`", sum(c.values()), _type_breakdown(c)] for slot, c in ranked]
    return _table(["slot", "件数", "押されたページの種類"], rows, align="lrl")


def table_home_sections(nav, events) -> list[str]:
    views: dict[str, int] = defaultdict(int)
    for r in nav:
        if r.get("eventName") == "home_section_view" and r.get("pagePath") == "/":
            views[r.get("slot", "")] += int(r.get("eventCount", 0))
    # 分母は計測が始まった日以降の page_view だけにする。計測前の日の page_view を
    # 混ぜると、導入後の数週間は到達率が実際より低く出る。開始日は NAV_LAUNCH ではなく
    # トップの区画の到達 (home_section_view) が最初に現れた日（マージ・配信が遅れた分も除くため）。
    # 別のページの nav_click の日付や、ISO 日付でない値 ("(other)" 等) では決めない。
    nav_dates = [str(r.get("date")) for r in nav
                 if r.get("eventName") == "home_section_view" and r.get("pagePath") == "/"
                 and _is_iso_date(r.get("date"))]
    first = min(nav_dates) if nav_dates else None
    pv = _sum(r for r in events if r.get("eventName") == "page_view" and r.get("pagePath") == "/"
              and (first is None or str(r.get("date")) >= first))
    known = [f"sec:{s}" for s in HOME_SECTIONS]
    extra = sorted(k for k in views if k not in known)
    rows = []
    for slot in known + extra:
        name = slot[4:] if slot.startswith("sec:") else slot
        if name in HOME_SECTIONS_CONDITIONAL:
            note = "条件付き（再訪者のみ表示）"
        elif name in HOME_SECTIONS_SEASONAL:
            note = f"時期のみ表示（{HOME_SECTIONS_SEASONAL[name]}）"
        else:
            note = ""
        rows.append([f"`{slot}`", views.get(slot, 0), _rate(views.get(slot, 0), pv), note])
    out = _table(["区画", "到達", "到達率", "備考"], rows, align="lrrl")
    since = f"（{first} 以降）" if first else ""
    return out + ["", f"到達率の分母 = トップ (`/`) の page_view {pv}{since}"]


def _xmas_first_day(clicks, nav) -> str | None:
    """作り直したクリスマスページの slot (xmas-*) が最初に現れた日。

    作り直す前のページ (slot は list-card*) の page_view を分母に混ぜないため。
    (g) と同じく、計測を入れた日ではなく実データに最初に出た日で決める (配信の遅れも除く)。
    集計の窓 (28 日) ではなく取得した期間ぜんぶの行で決める。窓の初日にクリックが
    0 件だっただけで、その日の page_view が分母から落ちないように。
    """
    days = [str(r.get("date")) for r in list(clicks) + list(nav)
            if str(r.get("slot", "")).startswith("xmas-")
            and _XMAS_PATH_RE.match(r.get("pagePath") or "")
            and _is_iso_date(r.get("date"))]
    return min(days) if days else None


def table_xmas(clicks, events, nav, first: str | None = None) -> list[str]:
    """first は _xmas_first_day を取得した期間ぜんぶで求めた日 (省略時は渡された行で求める)。"""
    first = first or _xmas_first_day(clicks, nav)
    if first is None:
        return [f"まだデータがありません（作り直したページの計測を入れた日: {XMAS_LAUNCH} 以降）"]

    def on_xmas(r) -> bool:
        return (bool(_XMAS_PATH_RE.match(r.get("pagePath") or "")) and _is_iso_date(r.get("date"))
                and str(r.get("date")) >= first)

    pv_by_page: dict[str, int] = defaultdict(int)
    for r in events:
        if r.get("eventName") == "page_view" and on_xmas(r):
            pv_by_page[r["pagePath"]] += int(r.get("eventCount", 0))
    nav_by_slot: dict[str, int] = defaultdict(int)
    article_by_page: dict[str, int] = defaultdict(int)
    for r in nav:
        if r.get("eventName") != "nav_click" or not on_xmas(r):
            continue
        n = int(r.get("eventCount", 0))
        nav_by_slot[r.get("slot", "")] += n
        if r.get("slot") in XMAS_TO_ARTICLE:
            article_by_page[r["pagePath"]] += n
    cta_by_slot: dict[str, int] = defaultdict(int)
    shop_by_page: dict[str, int] = defaultdict(int)
    for r in clicks:
        if not on_xmas(r):
            continue
        n = int(r.get("eventCount", 0))
        cta_by_slot[r.get("slot", "")] += n
        shop_by_page[r["pagePath"]] += n
    pv = sum(pv_by_page.values())

    rows = []
    # 本編へ (xmas-omcha-review) は nav_click で届くが、行き先はサイトの外なので
    # 「サイト内」のそのほかに混ぜず、自分の行で数える (navi-brain#237)
    omcha = {s for s, _ in XMAS_OMCHA_SLOTS}
    for kind, known, counts in (("サイト内", XMAS_NAV_SLOTS, nav_by_slot),
                                ("本編へ", XMAS_OMCHA_SLOTS, nav_by_slot),
                                ("店へ", XMAS_CTA_SLOTS, cta_by_slot)):
        names = {s for s, _ in known}
        for slot, label in known:
            rows.append([f"`{slot}`", label, kind, counts.get(slot, 0), _rate(counts.get(slot, 0), pv)])
        if kind == "本編へ":
            continue
        rest = sum(n for s, n in counts.items() if s not in names and s not in omcha)
        if rest:
            label = "ヘッダー・ページ内のほかのリンク" if kind == "サイト内" else "ほかの購入リンク"
            rows.append(["そのほか", label, kind, rest, _rate(rest, pv)])
    out = _table(["slot", "位置", "行き先", "件数", "page_view あたり"], rows, align="lllrr")

    pages = sorted(set(pv_by_page) | set(article_by_page) | set(shop_by_page),
                   key=_xmas_page_order)
    prow = []
    for p in pages:
        a, s, v = article_by_page.get(p, 0), shop_by_page.get(p, 0), pv_by_page.get(p, 0)
        prow.append([f"`{p}`", v, a, _rate(a, v), s, _rate(s, v)])
    ta, ts = sum(article_by_page.values()), sum(shop_by_page.values())
    prow.append(["**計**", pv, ta, _rate(ta, pv), ts, _rate(ts, pv)])
    out += ["", "ページごと（記事へ = `xmas-top3`・`xmas-table`・`xmas-card-article`、"
            "店へ = そのページの affiliate_click ぜんぶ）", ""]
    out += _table(["ページ", "page_view", "記事へ", "記事へ率", "店へ", "店へ率"], prow)
    out += ["", f"分母 = クリスマスページの page_view {pv}（{first} 以降）。"
            "`xmas-card-open` はたたみを閉じるときも数える"]
    if not any(r.get("eventName") == "nav_click" for r in nav):
        out.append("⚠️ この期間の nav_click の行がありません（取得の失敗を含む）。サイト内の列は 0 になっています")
    return out


def table_xmas_referred(events, nav) -> list[str]:
    """(l) クリスマスページから直接進んだページでの購入クリック (navi-brain#169 対策 5)。

    events のうち XMAS_REF_EVENT の行 (fetch 側で pageReferrer がクリスマスページのものだけ) を、
    来たクリスマスページごとに数える。「記事へ」は (h) と同じ nav_click の数で、割合の分母にする。
    数えるのは 1 つ先のページでの購入クリックだけ (さらに別のページへ移ってからの分は入らない)。
    """
    # 来たページが (h) と同じクリスマスページの形のものだけ。行き先がクリスマスページの分は
    # (h) の「店へ」に入っているので数えない (二重に数えない)
    ref_rows = [r for r in events if r.get("eventName") == XMAS_REF_EVENT
                and _XMAS_PATH_RE.match(r.get("referrer") or "")
                and not _XMAS_PATH_RE.match(r.get("pagePath") or "")]
    to_article: dict[str, int] = defaultdict(int)
    for r in nav:
        if (r.get("eventName") == "nav_click" and r.get("slot") in XMAS_TO_ARTICLE
                and _XMAS_PATH_RE.match(r.get("pagePath") or "")):
            to_article[r["pagePath"]] += int(r.get("eventCount", 0))
    if not ref_rows:
        return ["(クリスマスページから進んだ先での購入クリックなし。取得の失敗を含む)"]
    by_ref: dict[str, int] = defaultdict(int)
    by_dest: dict[str, int] = defaultdict(int)
    on_article = 0
    for r in ref_rows:
        n = int(r.get("eventCount", 0))
        by_ref[r.get("referrer", "")] += n
        by_dest[r.get("pagePath", "")] += n
        if page_type(r.get("pagePath", "")) == "記事":
            on_article += n
    refs = sorted(set(by_ref) | set(to_article), key=_xmas_page_order)
    rows = [[f"`{p}`", to_article.get(p, 0), by_ref.get(p, 0), _rate(by_ref.get(p, 0), to_article.get(p, 0))]
            for p in refs]
    ta, tc = sum(to_article.values()), sum(by_ref.values())
    rows.append(["**計**", ta, tc, _rate(tc, ta)])
    out = _table(["来たページ", "記事へ (nav_click)", "進んだ先での購入クリック", "記事へ 1 回あたり"], rows)
    top = sorted(by_dest.items(), key=lambda kv: (-kv[1], kv[0]))[:5]
    out += ["", "購入クリックのうち記事のページで押された分: "
            f"{on_article} / {tc}。多かった行き先: "
            + "・".join(f"`{p}` {n}" for p, n in top)]
    return out


def table_games(clicks, events, nav, *, path=GAMES_PATH, nav_slots=GAMES_NAV_SLOTS,
                cta_slots=GAMES_CTA_SLOTS, to_article=GAMES_TO_ARTICLE) -> list[str]:
    """(i) 家族で遊べるゲーム・(m) 室内遊具。作り直し前の版が無いページなので、分母は期間のページの page_view ぜんぶ。"""
    def on_page(r) -> bool:
        return (r.get("pagePath") or "") == path and _is_iso_date(r.get("date"))

    pv = sum(int(r.get("eventCount", 0)) for r in events
             if r.get("eventName") == "page_view" and on_page(r))
    nav_by_slot: dict[str, int] = defaultdict(int)
    for r in nav:
        if r.get("eventName") == "nav_click" and on_page(r):
            nav_by_slot[r.get("slot", "")] += int(r.get("eventCount", 0))
    cta_by_slot: dict[str, int] = defaultdict(int)
    for r in clicks:
        if on_page(r):
            cta_by_slot[r.get("slot", "")] += int(r.get("eventCount", 0))
    if not pv and not nav_by_slot and not cta_by_slot:
        return [f"まだデータがありません（`{path}` の page_view・クリックが無い）"]
    rows = []
    for kind, known, counts in (("サイト内", nav_slots, nav_by_slot),
                                ("店へ", cta_slots, cta_by_slot)):
        names = {s for s, _ in known}
        for slot, label in known:
            rows.append([f"`{slot}`", label, kind, counts.get(slot, 0), _rate(counts.get(slot, 0), pv)])
        rest = sum(n for s, n in counts.items() if s not in names)
        if rest:
            label = "ヘッダー・ページ内のほかのリンク" if kind == "サイト内" else "ほかの購入リンク"
            rows.append(["そのほか", label, kind, rest, _rate(rest, pv)])
    out = _table(["slot", "位置", "行き先", "件数", "page_view あたり"], rows, align="lllrr")
    article = sum(nav_by_slot.get(s, 0) for s in to_article)
    shop = sum(cta_by_slot.values())
    out += ["", f"page_view {pv}・記事へ {article}（{_rate(article, pv)}）・店へ {shop}（{_rate(shop, pv)}）。"
            f"記事へ = {'・'.join(f'`{s}`' for s in to_article)}、"
            "店へ = このページの affiliate_click ぜんぶ。"
            f"`{cta_slots[0][0].removesuffix('-shop')}-open` はたたみを閉じるときも数える"]
    if not any(r.get("eventName") == "nav_click" for r in nav):
        out.append("⚠️ この期間の nav_click の行がありません（取得の失敗を含む）。サイト内の列は 0 になっています")
    return out


def table_games_entry(events, top: int = 15) -> list[str]:
    """(q) /family-games/ の page_view を、1 つ前のページごとに数える。"""
    by_ref: dict[str, int] = defaultdict(int)
    for r in events:
        if r.get("eventName") == GAMES_REF_EVENT:
            by_ref[r.get("referrer", "")] += int(r.get("eventCount", 0))
    if not by_ref:
        return ["(データなし。取得の失敗を含む)"]
    total = sum(by_ref.values())
    outside = {EXTERNAL_REF: "サイトの外 (検索・SNS など)", NO_REF: "参照元なし (直接・アプリなど)"}
    inside = sorted(((p, n) for p, n in by_ref.items() if p not in outside), key=lambda kv: (-kv[1], kv[0]))
    rows = [[label, by_ref.get(k, 0), _rate(by_ref.get(k, 0), total)] for k, label in outside.items()]
    n_in = sum(n for _, n in inside)
    rows.append(["サイトの中 (下はその内訳)", n_in, _rate(n_in, total)])
    rows += [[f"`{p}`", n, _rate(n, total)] for p, n in inside[:top]]
    rest = sum(n for _, n in inside[top:])
    if rest:
        rows.append(["そのほかのページ", rest, _rate(rest, total)])
    return _table(["1 つ前のページ", "page_view", "割合"], rows)


def table_videos(nav, events) -> list[str]:
    """(p) 動画の再生。ページ種類 × 位置の件数と、同じ種類のページの page_view あたり。"""
    counts: dict[tuple[str, str], int] = defaultdict(int)
    for r in nav:
        if r.get("eventName") == VIDEO_EVENT:
            counts[(page_type(r.get("pagePath", "")), r.get("slot", ""))] += int(r.get("eventCount", 0))
    if not counts:
        return ["(video_play なし。取得の失敗を含む)"]
    pv: dict[str, int] = defaultdict(int)
    for r in events:
        if r.get("eventName") == "page_view":
            pv[page_type(r.get("pagePath", ""))] += int(r.get("eventCount", 0))
    labels = dict(VIDEO_SLOTS)
    rows = [[t, f"`{s}`", labels.get(s, ""), n, _rate(n, pv[t])]
            for (t, s), n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]
    rows.append(["**計**", "", "", sum(counts.values()), ""])
    return _table(["ページの種類", "slot", "位置", "再生", "page_view あたり"], rows, align="lllrr")


def _section_no(slot: str) -> int | None:
    """"h2:07" / "h2:07|buy-top" → 7。形が違えば None。"""
    head = (slot or "").split("|", 1)[0]
    if not head.startswith("h2:") or not head[3:].isdigit():
        return None
    return int(head[3:])


def table_article_sections(nav, events, clicks) -> list[str]:
    """(k) 記事の H2 の到達率と、購入クリックの直前のセクションの内訳 (navi-brain#165 R0)。

    到達率の分母は記事ページの page_view。記事ごとに H2 の数が違うので、後ろの番号ほど
    「その番号まである記事」が減る (到達率が下がるのは読まれないからとは限らない)。
    そのため h2:01 に対する割合も並べる。分母は (g) と同じく、到達の行が最初に出た日以降。
    """
    views: dict[int, int] = defaultdict(int)
    first_dates = []
    for r in nav:
        if r.get("eventName") != "article_section_view":
            continue
        n = _section_no(r.get("slot", ""))
        if n is None:
            continue
        views[n] += int(r.get("eventCount", 0))
        if _is_iso_date(r.get("date")):
            first_dates.append(str(r.get("date")))
    by_sec: dict[int, int] = defaultdict(int)
    by_sec_cta: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for r in nav:
        if r.get("eventName") != "article_click_section":
            continue
        slot = r.get("slot", "")
        n = _section_no(slot)
        if n is None:
            continue
        cta = slot.split("|", 1)[1] if "|" in slot else "(不明)"
        c = int(r.get("eventCount", 0))
        by_sec[n] += c
        by_sec_cta[n][cta] += c
        if _is_iso_date(r.get("date")):
            first_dates.append(str(r.get("date")))
    if not views and not by_sec:
        return ["まだデータがありません（計測: hugo/assets/js/article_section.js）"]
    first = min(first_dates) if first_dates else None
    pv = _sum(r for r in events if r.get("eventName") == "page_view"
              and _ARTICLE_RE.match(r.get("pagePath") or "")
              and (first is None or str(r.get("date")) >= first))
    base = views.get(1, 0)
    out = ["到達 (`article_section_view`: 本文の H2 が画面内に連続 2 秒)", ""]
    rows = []
    for n in sorted(views):
        if n > ARTICLE_SECTION_ROWS:
            break
        rows.append([f"`h2:{n:02d}`", views[n], _rate(views[n], pv), _rate(views[n], base)])
    rest = sum(v for n, v in views.items() if n > ARTICLE_SECTION_ROWS)
    if rest:
        rows.append([f"`h2:{ARTICLE_SECTION_ROWS + 1:02d}` 以降", rest, "—", "—"])
    out += _table(["セクション", "到達", "到達率", "h2:01 比"], rows, align="lrrr")
    since = f"（{first} 以降）" if first else ""
    out += ["", f"到達率の分母 = 記事ページの page_view {pv}{since}。"
                "番号が後ろほど、その番号まである記事が減る点に注意"]
    total = sum(by_sec.values())
    out += ["", "購入クリックの直前のセクション (`article_click_section`)", ""]
    if not total:
        return out + ["(article_click_section なし)"]
    rows = []
    for n in sorted(by_sec):
        ranked = sorted(by_sec_cta[n].items(), key=lambda kv: (-kv[1], kv[0]))[:3]
        rows.append([f"`h2:{n:02d}`" + ("（最初の H2 より上）" if n == 0 else ""),
                     by_sec[n], _rate(by_sec[n], total),
                     "・".join(f"{k} {v}" for k, v in ranked)])
    out += _table(["セクション", "クリック", "割合", "押された位置 (上位 3)"], rows, align="lrrl")
    art_clicks = _sum(r for r in clicks if _ARTICLE_RE.match(r.get("pagePath") or "")
                      and (first is None or str(r.get("date")) >= first))
    out += ["", f"同じ期間の記事ページの affiliate_click {art_clicks}（差は article_section.js を"
                "読まない古い HTML と、本文に H2 の無い記事の分）"]
    return out



def table_countries(events, start: date, end: date, weeks: int) -> list[str]:
    """(o) 全ての国と日本の比較 (navi-brain#281)。

    events の page_view は日本だけ (fetch 側で絞る)。全ての国の分は eventName が
    "all:" で始まる行。日本の購入クリックは affiliate_click の行 (events 側) を使う。
    """
    if not any(str(r.get("eventName", "")).startswith("all:") for r in events):
        return ["(全ての国の行がありません。取得の失敗を含む)"]
    rows = []
    for ws, we in week_windows(start, end, weeks):
        def total(name, article_only=False):
            return _sum(r for r in events if r.get("eventName") == name and _in(r.get("date"), ws, we)
                        and (not article_only or page_type(r.get("pagePath", "")) == "記事"))
        pv_all, pv_jp = total("all:page_view"), total("page_view")
        rows.append([f"{ws:%m-%d}〜{we:%m-%d}", pv_all, pv_jp, _rate(pv_jp, pv_all),
                     total("all:affiliate_click"), total("affiliate_click"),
                     _rate(total("all:affiliate_click", True), total("all:page_view", True)),
                     _rate(total("affiliate_click", True), total("page_view", True))])
    if not rows:
        return ["(7 日に満たないため比較なし)"]
    return _table(["週", "page_view 全ての国", "page_view 日本", "日本の割合", "クリック 全ての国",
                   "クリック 日本", "記事のクリック率 全ての国", "記事のクリック率 日本"], rows)


# ---------------------------------------------------------------- 全体

def build_report(clicks: list[dict], events: list[dict], meta: dict, *,
                 summary_days: int = 28, trend_weeks: int = 8, top: int = 20,
                 name_of=None, nav: list[dict] | None = None,
                 repo_root: pathlib.Path | None = None) -> str:
    rng = meta.get("range") or {}
    fetched_start = date.fromisoformat(rng["start"])
    end = date.fromisoformat(rng["end"])
    s_start = max(fetched_start, end - timedelta(days=summary_days - 1))
    s_clicks = [r for r in clicks if _in(r.get("date"), s_start, end)]
    s_events = [r for r in events if _in(r.get("date"), s_start, end)]
    s_nav = [r for r in (nav or []) if _in(r.get("date"), s_start, end)]

    out = [
        "## 購入リンクのクリック (navi.omcha.jp)",
        "",
        f"- 期間: **{s_start}〜{end}** (日本時間・両端込み)。推移の表は {fetched_start}〜{end}",
        "- 数え方: `affiliate_click` だけを数える。追従バー (`m_sticky_tap`) とセール告知"
        " (`sale_notice_click`) は押すと `affiliate_click` も飛ぶので、それらは足さない",
        f"- {BUY_BOX_LAUNCH:%m-%d} より前の HTML (`data-cta-slot` の無いもの) のクリックは"
        " `buy-box` / `body` として数えられる。推移の表の ※ は記事の購入ボタンを入れた週",
        "- page_view と診断のイベントは hostName が navi.omcha.jp のものだけ",
        "- (o) 以外の表は**日本からのアクセスだけ** (`countryId` = JP。navi-brain#281)。2026-12-17〜22 は"
        "海外のボットで全ての国の page_view が膨らんでいる。以前に投稿した表は全ての国で数えたままで、"
        "書き換えない。日本の IP を使うボットは除けていない",
    ]
    for w in meta.get("warnings") or []:
        out.append(f"- ⚠️ {w}")
    if not s_clicks and not s_events:
        out += ["", "この期間のデータはありません。"]
    out += ["", "### (o) 全ての国と日本の比較 (週ごと)", ""]
    out += table_countries(events, fetched_start, end, trend_weeks)
    out += ["", f"### (a) クリックの多いページ 上位 {top}", ""]
    out += table_top_pages(s_clicks, s_events, top, name_of)
    out += ["", "### (b) 押された位置 (slot × network)", ""]
    out += table_slot_network(s_clicks)
    out += ["", "### (c) ページ種類 × slot", ""]
    out += table_page_type_slot(s_clicks)
    out += ["", f"### (d) 週ごとの推移 (直近 {trend_weeks} 週)", "",
            "記事の購入ボタン = `buy-*`・`buy-box` / 価格カード = `price-*` / "
            "特集・一覧 = `list-card*`・`ranking*`・`xmas-*`・`games-*`・`indoor-*`・`magnet-*`。記事のクリック率 = 記事ページの"
            " affiliate_click ÷ 記事ページの page_view", ""]
    out += table_weekly(clicks, events, fetched_start, end, trend_weeks)
    out += ["", "### (e) 診断の流れ (診断ページの分)", ""]
    out += table_diagnosis(s_clicks, s_events)
    if s_nav:
        out += ["", "### (f) サイト内の移動 (nav_click)", "",
                f"slot ごとの件数の上位 {NAV_TOP}。ヘッダー = `menu:*`・年齢ピル/カテゴリ = "
                "`catnav:*`・トップの商品カードは `home:<区画>`", ""]
        out += table_nav_click(s_nav)
        out += ["", "### (g) トップの区画の到達 (home_section_view)", "",
                "区画の見出しが初めて画面に入った数 ÷ 同期間のトップの page_view", ""]
        out += table_home_sections(s_nav, s_events)
    else:
        out += ["", "### (f)(g) サイト内の移動・トップの区画の到達", "",
                f"まだデータがありません（計測を入れた日: {NAV_LAUNCH} 以降）"]
    out += ["", "### (h) クリスマスページ (`/xmas-age-*/`)", ""]
    out += table_xmas(s_clicks, s_events, s_nav, first=_xmas_first_day(clicks, nav or []))
    out += ["", "### (l) クリスマスページから進んだ先での購入クリック", "",
            "クリスマスページから直接開いたページ (GA4 の pageReferrer がクリスマスページ) で押された"
            " affiliate_click。(h) の「店へ」はクリスマスページの上で押された分で、ここには入らない", ""]
    out += table_xmas_referred(s_events, s_nav)
    out += ["", f"### (i) 家族で遊べるゲーム (`{GAMES_PATH}`)", ""]
    out += table_games(s_clicks, s_events, s_nav)
    out += ["", f"### (q) `{GAMES_PATH}` をどこから開いたか", ""]
    out += table_games_entry(s_events)
    out += ["", f"### (m) 体を動かす室内遊具 (`{INDOOR_PATH}`)", ""]
    out += table_games(s_clicks, s_events, s_nav, path=INDOOR_PATH, nav_slots=INDOOR_NAV_SLOTS,
                       cta_slots=INDOOR_CTA_SLOTS, to_article=INDOOR_TO_ARTICLE)
    out += ["", f"### (n) マグネットブロック (`{MAGNET_PATH}`)", ""]
    out += table_games(s_clicks, s_events, s_nav, path=MAGNET_PATH, nav_slots=MAGNET_NAV_SLOTS,
                       cta_slots=MAGNET_CTA_SLOTS, to_article=MAGNET_TO_ARTICLE)
    if repo_root is not None:
        import article_type_report  # navi-brain#165 T7
        out += ["", "### (j) 記事の型ごとの成果 (検索 → page_view → 購入クリック)", ""]
        out += article_type_report.table_article_types(s_clicks, s_events, s_start, end, repo_root)
    out += ["", "### (k) 記事のセクションの到達と購入クリックの直前のセクション", ""]
    out += table_article_sections(s_nav, s_events, s_clicks)
    out += ["", "### (p) 動画の再生 (video_play)", "",
            "押して再生を始めた数。記事の 1 本目の動画は YouTube の埋め込みなので入らない。"
            "page_view あたりの分母は、動画の無いページも含む", ""]
    out += table_videos(s_nav, s_events)
    out += ["", f"<sub>fetched_at: {meta.get('fetched_at', '')}</sub>", ""]
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--rows", required=True, help="fetch_ga4_affiliate_clicks.py の --out")
    p.add_argument("--meta", required=True, help="fetch_ga4_affiliate_clicks.py の --meta-out")
    p.add_argument("--out", required=True, help="Markdown の書き出し先")
    p.add_argument("--summary-days", type=int, default=28)
    p.add_argument("--trend-weeks", type=int, default=8)
    p.add_argument("--top", type=int, default=20)
    p.add_argument("--repo-root", default=str(REPO_ROOT),
                   help="記事・固定ページの名前を引くリポジトリの場所")
    args = p.parse_args(argv)

    clicks, events, nav = load_rows(pathlib.Path(args.rows))
    meta = json.loads(pathlib.Path(args.meta).read_text(encoding="utf-8"))
    md = build_report(clicks, events, meta, summary_days=args.summary_days,
                      trend_weeks=args.trend_weeks, top=args.top,
                      name_of=build_name_lookup(pathlib.Path(args.repo_root)), nav=nav,
                      repo_root=pathlib.Path(args.repo_root))
    out = pathlib.Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8", newline="\n") as f:
        f.write(md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
