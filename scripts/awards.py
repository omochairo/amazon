"""おもちゃ・ゲーム・絵本の賞のデータベース (navi-brain#293)。

``data/awards/<賞>.json`` に、公表された受賞作の一覧を 1 件 1 行で持つ:

  [年, 賞の段階, 商品名, 会社, 番号の並び]      番号 = ISBN・ASIN・JAN。分かるものだけ

どの商品がどの賞に当たるかは award_match.py が突き合わせ、``data/award_marks.json`` に残す。記事のページには
``marks_of`` の答えを「🏆 日本おもちゃ大賞2024 大賞」のような印で出す。**点には入れない。**

  python scripts/awards.py update            # 前に見てから 30 日たった賞だけ、新しい分を取り直す
  python scripts/awards.py update --all      # 初回から全部取り直す (取り方を変えたときだけ)
  python scripts/awards.py update --only toyaward

賞を足すときは ``AWARDS`` に 1 行と、取り方の関数を 1 つ書く。入れるのは、審査か投票で選ばれ、受賞作の一覧が
文字で公表されているものだけ。推薦リスト・ノミネート・選定図書・売れ行きの順位は受賞ではないので入れない。
2026-12-28 に数えて、当てはまる商品がほとんど無かった賞 (日本子育て支援大賞 1・マザーズセレクション大賞 1・
ペアレンティングアワード 0・ウッドデザイン賞 1) は入れていない。

日本おもちゃ大賞の公式の一覧は最新年の画像だけの PDF で、文字では読めない。そこで全部門を書き写している
daivoy.com を読む。2026-12-28 に、2008〜2023 年を Wikipedia、2024 年をホビージャパン、2026 年を公式の PDF と
おもちゃ情報net に突き合わせ、受賞作の食い違いが無いことを確かめた。2025 年は、大賞 8 件だけ確かめた。

ボードゲームの賞は、日本語の題が付いた一覧でないと商品と突き合わせられないので、ぼくボドのまとめを読む。
2026-12-28 に、キッズゲーム大賞 26 件とドイツゲーム賞 405 件をドイツ語版、日本ボードゲーム大賞 352 件を
主催者 (ゆうもあ) の各年のページに突き合わせ、作品の食い違いは無かった。メンサセレクトは英語版 Wikipedia の一覧に、2013 年までの
日本語の題だけを別のページから足す。どれも会社が書いていないので、AI が同じ品と答えたときだけ印が付く。
当てはまる商品が 0〜1 品だった賞 (フランス年間ゲーム大賞・ゲームマーケット大賞・すごろくやゲーム大賞の大賞) は入れていない。
"""
from __future__ import annotations

import argparse
import functools
import html
import http.client
import http.cookiejar
import json
import pathlib
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, NamedTuple, Optional

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
REL_DIR = pathlib.Path("data") / "awards"
MARKS_PATH = pathlib.Path("data") / "award_marks.json"
RECHECK_DAYS = 30
PLACES = 10                # 絵本とゲームの賞の順位は、ここまでを受賞とみなす
KEEP_RATE = 0.7            # 取り直して前のこの割合より減った年は、前の分を残す
_JST = timezone(timedelta(hours=9))
_FAILED = (OSError, http.client.HTTPException, ValueError, KeyError, TypeError, AttributeError)     # 通信か、ページの形

Row = List[Any]                       # [年, 段階, 商品名, 会社, [番号]]
Get = Callable[..., str]


def _text(s: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", s or "")).split())


# ---------------------------------------------------------------- 取り方 (賞ごと)。(年を問わない) 行の並びを返す

_RANK = r"(大\s*賞|優\s*秀\s*賞)"


def parse_toyaward(page: str) -> list[Row]:
    """1 年分。2018 年からは「[大 賞]商品名」の見出し、2017 年までは表。取り消された受賞は、もとの一覧から消えている。"""
    m = re.search(r"日本おもちゃ大賞\s*(20\d\d)", _text(" ".join(re.findall(r"<h[12][^>]*>(.*?)</h[12]>", page, re.S))))
    if not m:
        return []
    year, body = int(m.group(1)), page[page.find("entry-content"):]
    heads = list(re.finditer(r"<h[234][^>]*>(.*?)</h[234]>", body, re.S))
    out: list[Row] = []
    for i, h in enumerate(heads):
        won = re.match(r"\[\s*" + _RANK + r"\s*\]\s*(.+)", _text(h.group(1)))
        if not won:
            continue
        block = body[h.end():heads[i + 1].start() if i + 1 < len(heads) else len(body)]
        maker = re.search(r"メーカー\s*(?:</[a-z]+>\s*)*<td[^>]*>(.*?)</td>", block, re.S)
        ids = sorted(set(re.findall(r"/dp/([A-Z0-9]{10})\b", block)) | set(re.findall(r"jancode=(\d{13})\b", block)))
        out.append([year, re.sub(r"\s", "", won.group(1)), won.group(2), _text(maker.group(1)) if maker else "", ids])
    if out:
        return out
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", body, re.S):
        cells = [_text(c) for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, re.S)]
        rank = next((c for c in cells if re.fullmatch(_RANK, c)), "")
        if rank and len(cells) >= 3:                          # 写真の列が「–」の年があるので、終わりの 2 列を見る
            out.append([year, re.sub(r"\s", "", rank), cells[-2], cells[-1], []])
    return out


def _toyaward(get: Get, years: list[int]) -> list[Row]:
    out = parse_toyaward(get("https://daivoy.com/toy-awards-latest/"))
    newest = out[0][0] if out else 0
    for y in years:
        if y < newest and y != 2020:                          # 2020 年は賞が無かった。今年の分は latest にだけある
            rows = parse_toyaward(get(f"https://daivoy.com/toy-awards-{y}/"))
            if not rows:
                raise ValueError(f"日本おもちゃ大賞 {y} 年の一覧の形が違う")
            out += rows
    return out


def parse_goodtoy(page: str, year: int) -> list[Row]:
    page = re.sub(r"<!--.*?-->", "", page, flags=re.S)
    rows = [[year, "", _text(a), _text(b), []] for a, b in
            re.findall(r"<h4[^>]*>(.*?)</h4>\s*(?:<p[^>]*>(.*?)</p>)?", page, re.S)]
    return [r for r in rows if r[2] and r[3]]                 # 会社名の無い見出しは、画面の使い方の案内


def _goodtoy(get: Get, years: list[int]) -> list[Row]:
    out: list[Row] = []
    for y in years:
        try:
            out += parse_goodtoy(get(f"https://goodtoy.jp/archive/{y}/"), y)
        except OSError:
            if y < max(years):                                # 今年の分は、発表の前ならページが無い
                raise
    return out


# 玩具・ベビー用品・文具・絵本・知育教材・スポーツ・楽器・乗り物・プログラミング。建物やサービスは読まない
_KIDS_OBJECTS = ("0100", "0200", "0210", "0220", "0230", "0240", "0300", "0310", "0800", "1240")
_KIDS = "https://kidsdesignaward.jp/search/query?"


def parse_kidsdesign(page: str) -> tuple[list[Row], int]:
    """画面に埋め込まれたデータから (行, 全部で何頁か)。"""
    m = re.search(r'const shDatas = JSON\.parse\("(.*?)"\);?\s*\n', page, re.S)
    if not m:
        raise ValueError("キッズデザイン賞の一覧の形が違う")
    d = json.loads(json.loads(f'"{m.group(1)}"'))
    rows = [[int(x["year"]), "", _text(x["work_name"]), _text(x["corporation"]), []] for x in d["data"]]
    return rows, int(d["last_page"])


def _kidsdesign(get: Get, years: list[int]) -> list[Row]:
    out: list[Row] = []
    what = [("object[]", o) for o in _KIDS_OBJECTS]
    for y in years:
        rows, last = parse_kidsdesign(get(_KIDS + urllib.parse.urlencode([*what, ("year[]", y)])))
        out += rows
        for p in range(2, last + 1):                          # 2 頁目からは、前に見た条件の続きが返る
            out += parse_kidsdesign(get(_KIDS + f"page={p}"))[0]
    return out


_GMARK = "https://g-mark.io/api/award/winners?"
_GMARK_KINDS = ("cc3e6e19-9fc8-47ec-860d-fbb0565e123b",)      # キッズ／教育


def parse_gooddesign(page: str) -> tuple[list[Row], int]:
    d = json.loads(page)

    def ja(v: Any) -> str:
        return _text(str((v or {}).get("ja") or ""))
    out = []
    for hit in (d.get("_embedded") or {}).get("searchHitList") or []:
        c = hit["content"]
        makers = [ja(x.get("name")) for x in c.get("companies") or []] or [ja(c.get("businessOwner"))]
        out.append([int(c["year"]), "", ja(c["properName"]) or ja(c["generalName"]), "／".join(m for m in makers if m), []])
    return out, int(d["page"]["totalPages"])


def _gooddesign(get: Get, years: list[int]) -> list[Row]:
    out: list[Row] = []
    for kind in _GMARK_KINDS:
        p, last = 0, 1
        while p < last:
            q = [("winnerCategories", kind), ("size", 100), ("page", p), *[("years", y) for y in years]]
            rows, last = parse_gooddesign(get(_GMARK + urllib.parse.urlencode(q)))
            out, p = out + rows, p + 1
    return out


def parse_spieldesjahres(raw: str) -> list[Row]:
    """日本語版 Wikipedia の表 (日本語の題と、もとの題)。"""
    raw = re.sub(r"<ref[^>]*/>|<ref.*?</ref>", "", raw, flags=re.S)
    raw = re.sub(r"\{\{仮リンク\|([^|}]*)(?:\|[^}]*?label=([^}|]*))?[^}]*\}\}", lambda m: m.group(2) or m.group(1), raw)
    raw = re.sub(r"\{\{Lang-[^|}]*\|([^}]*)\}\}", r"\1", raw)
    raw = re.sub(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]", r"\1", raw)
    out: list[Row] = []
    main, _, expert = raw.partition("=== エキスパート賞 ===")
    for rank, part in (("", main), ("エキスパート賞", expert)):
        for row in re.split(r"\n\|-", part):
            c = [x.lstrip("|").strip() for x in row.split("\n") if x.startswith("|")]
            if len(c) >= 3 and re.match(r"(19|20)\d\d年", c[0]):
                name = re.sub(r"\s*\((?:ボードゲーム|カードゲーム|ゲーム)\)", "", c[1])
                out.append([int(c[0][:4]), rank, _text(f"{name} / {c[2]}"), "", []])
    return out


def _spieldesjahres(get: Get, years: list[int]) -> list[Row]:
    return parse_spieldesjahres(get("https://ja.wikipedia.org/w/index.php?action=raw&title="
                                    + urllib.parse.quote("ドイツ年間ゲーム大賞")))


def parse_bokuboard(page: str) -> list[tuple[int, str, str, str]]:
    """ぼくボドの年ごとの一覧。(年, 小見出し, 部門か順位, 商品名)。大賞の札が先、2 位からの表が後。"""
    out = []
    for year, part in re.findall(r'<section class="yr" id="y(\d{4})">(.*?)</section>', page, re.S):
        part, head = re.sub(r'<span class="nm">(.*?)</span>', r"\1", part), ""
        for m in re.finditer(r'<p class="r-h">(?P<head>.*?)</p>|<(?P<tag>article|li)\b.*?</(?P=tag)>', part, re.S):
            if m["head"] is not None:
                head = _text(m["head"])
                continue
            said = [_text(x) for x in re.findall(r'class="(?:cat|r-k)\b[^"]*">(.*?)</span>', m[0], re.S)]
            names = [_text(x.replace("日本のゲーム", "")) for _, x in re.findall(
                r'<(h4|p|a|span) class="(?:g-name|r-n|g-orig|r-o)"[^>]*>(.*?)</\1>', m[0], re.S)]
            if said and names:
                out.append((int(year), head if m["tag"] == "li" else "", "・".join(said), " / ".join(dict.fromkeys(n for n in names if n))))
    return out


def _boku_rank(head: str, said: str) -> Optional[str]:
    """印に出す段階。受賞ではないもの (ノミネート・参考の順位・11 位から下) は None。"""
    place = re.match(r"(\d+)位", said)
    if re.search("ノミネート|参考", head + said) or place and int(place[1]) > PLACES:
        return None
    part = re.search(r"([^・]+部門)の\d+位から", head)       # 日本ボードゲーム大賞は 2007 年まで部門ごとの順位
    if place:
        return f"{part[1]} {said}" if part else said
    if "投票部門 大賞" in said:
        return "大賞"
    if said.startswith("キッズ"):
        return "キッズ部門 1位" if said == "キッズ部門" else "キッズ部門 入賞"
    return said if re.search(r"[賞級]$", said) else f"{said}部門"


def _boku(slug: str, only: Optional[str] = None) -> Callable[[Get, List[int]], List[Row]]:
    """ぼくボドの、賞ごとの全部の年を載せた 1 ページ。only = この部門だけを、それ自体の賞として読む。"""
    def read(get: Get, years: list[int]) -> list[Row]:
        out: dict[tuple[int, str], Row] = {}               # 同じ年に同じ品が 2 度出たら、先 (上の段階) を残す
        for year, head, said, name in parse_bokuboard(get(f"https://boku-boardgame.net/{slug}")):
            rank = ("" if said == only else None) if only else _boku_rank(head, said)
            if rank is not None:
                out.setdefault((year, name.split(" / ")[0]), [year, rank, name, "", []])
        return list(out.values())
    return read


def parse_mensa(raw: str) -> list[Row]:
    """英語版 Wikipedia の表。題は英語だけ。"""
    out: list[Row] = []
    table = re.sub(r"<ref[^>]*/>|<ref.*?</ref>|<!--.*?-->", "", raw, flags=re.S).partition("\n|}")[0]
    for row in re.split(r"\n\|-", table):
        year = re.match(r"\s*\|\s*(\d{4})", row)
        for name in re.findall(r"\n\*\s*(.*)", row) if year else ():
            name = re.sub(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]|''", r"\1", name)
            out.append([int(year[1]), "", _text(re.sub(r"\[http[^\]]*\]|\s*\(.*\)\s*$", "", name)), "", []])
    return out


def mensa_names(page: str) -> dict[str, str]:
    """英語の題 → 日本語の題 (「ラッシュアワー　Rush Hour」「禁断の砂漠（Forbidden Desert）」)。2013 年までの受賞作だけある。"""
    out = {}
    for line in re.split(r"<br\s*/?>|</?t[hdr]\b[^>]*>", page):
        name = re.sub(r"\s*[（(]([^）)]*)[）)]$", r" \1", _text(line))
        ja, *en = re.split(r"(?<=[^\x00-\x7f])\s(?=[!-~])", name, maxsplit=1)
        if en:
            out[_letters(en[0])] = ja
    return out


def _letters(s: str) -> str:
    return re.sub(r"[\W_]+", "", s.lower())


def _mensa(get: Get, years: list[int]) -> list[Row]:
    rows = parse_mensa(get("https://en.wikipedia.org/w/index.php?action=raw&title=List_of_Mensa_Select_recipients"))
    newest = max(r[0] for r in rows)                      # 載るのが 1 年以上遅れる。そのときは、いちばん新しい年を読み直す
    rows = [r for r in rows if r[0] >= min(years[0], newest)]
    if years[0] <= 2013:                                  # 初回だけ。あとは写しに残っている
        ja = mensa_names(get("http://boardgame.minibird.jp/america/mensaselect"))
        if not ja:
            raise ValueError("メンサセレクトの日本語の題が読めない")
        for r in rows:
            r[2] = " / ".join(filter(None, (ja.get(_letters(r[2])), r[2])))
    return rows


def parse_jelly(page: str) -> Optional[str]:
    """「2016年のジェリー大賞は「 ナンジャモンジャ 」に決定いたしました」。店ごとの 1 品 (店舗賞) は読まない。該当なしは空。"""
    m = re.search(r"年の\s*「?\s*ジェリー大賞\s*」?\s*は(?:\s*「([^」]{1,80})」\s*に(?:決定|選)|[^「」]{0,20}該当なし)", _text(page))
    return (m[1] or "").strip() if m else None


def _jelly(get: Get, years: list[int]) -> list[Row]:
    out: list[Row] = []
    for y in range(max(2016, min(years) - 1), max(years) + 1):   # 去年が該当なしでも、何も読めないことにはしない
        try:
            name = parse_jelly(get(f"https://jellyjellycafe.com/award{y}"))
        except OSError:
            if y < max(years):                                # 今年の分は 12 月に出る
                raise
            continue
        if name is None:
            raise ValueError(f"ジェリー大賞 {y} 年のページの形が違う")
        if name:
            out.append([y, "", name, "", []])
    return out


_ERA = {"令和": 2018, "平成": 1988, "昭和": 1925}


def _round(head: str) -> Any:
    """「第18回MOE絵本屋さん大賞2025」→ 2025。年が書いていなければ「第13回」。"""
    m = re.search(r"(?<!\d)((?:19|20)\d\d)(?!\d)", head)
    if m:
        return int(m.group(1))
    m = re.search(r"(令和|平成|昭和)(元|\d+)年", head)
    if m:
        return _ERA[m.group(1)] + (1 if m.group(2) == "元" else int(m.group(2)))
    m = re.search(r"第\d+回", head)
    return m.group(0) if m else 0


def parse_ehon(page: str) -> list[Row]:
    """絵本屋ピクトブックの賞のページ。本ごとに ISBN がある。題は h4 で、表紙の画像が無い本だけ p。"""
    out: list[Row] = []
    head = rank = ""
    first = re.search(r"<h2[^>]*wp-block-heading", page)
    for m in re.finditer(r"<h2[^>]*>(.*?)</h2>|<h3[^>]*>(.*?)</h3>|/book/isbn-(\d{13})/(?:(?!/book/isbn-|<h[23]).)*?<(?:h4|p) class=\"title\">(.*?)</(?:h4|p)>"
                         r"\s*<div class=\"metadata\">(.*?)<div class=\"target-age|(この絵本特集をシェア)",
                         page[first.start() if first else 0:], re.S):
        if m.group(6):
            break
        if m.group(1) is not None:
            head, rank = _text(m.group(1)), ""
        elif m.group(2) is not None:
            rank = _text(m.group(2))
        elif _round(head):
            place = re.match(r"第?(\d+)位", rank)
            if place and int(place.group(1)) > PLACES:
                continue
            by = [_text(x) for x in re.findall(r"<span>(.*?)</span>", m.group(5), re.S)]
            part = re.search(r"(新人賞|ファーストブック賞|パパママ賞)", head)
            out.append([_round(head), _ehon_rank(rank, part.group(1) if part else ""), _text(m.group(4)),
                        by[-1] if by else "", [m.group(3)]])
    return out


def _ehon_rank(rank: str, part: str) -> str:
    """「第1位（同時受賞）」→「1位」。講談社絵本賞の「受賞者：…」のように段階でないものは空。"""
    rank = re.sub(r"[（【(].*", "", rank)
    rank = re.sub(r"^第(\d+)位", r"\1位", re.sub(r"^日本絵本賞(?=.)", "", rank)).strip()
    rank = re.sub(r"^\d+位\s*(?=\S*大賞$)", "", rank)      # 「1位 大賞」「9位 準大賞」
    if "受賞者" in rank or rank in ("日本絵本賞", "受賞作品"):
        rank = ""
    return f"{part} {rank}".strip() if part and part not in rank else rank


def _ehon(slug: str) -> Callable[[Get, List[int]], List[Row]]:
    def read(get: Get, years: list[int]) -> list[Row]:
        url = f"https://pictbook.info/feature/{slug}/"
        page = get(url)
        last = max([int(x) for x in re.findall(r"\?page=(\d+)", page)] + [1])
        out = parse_ehon(page)
        for p in range(2, last + 1):                          # 新しい回が前にある
            if len({r[0] for r in out}) > len(years):         # いちばん古い回は、次の頁に続いているかもしれない
                return [r for r in out if r[0] != out[-1][0]]
            out += parse_ehon(get(f"{url}?page={p}"))
        return out
    return read


class Award(NamedTuple):
    name: str                         # 印に出す名前
    book: bool                        # 絵本の賞 (ISBN だけで突き合わせる)
    first: int                        # 一覧の最初の年
    read: Callable[[Get, List[int]], List[Row]]


# 並び順 = 印を並べる順
AWARDS: Dict[str, Award] = {
    "toyaward": Award("日本おもちゃ大賞", False, 2008, _toyaward),
    "goodtoy": Award("グッド・トイ", False, 2000, _goodtoy),
    "spieldesjahres": Award("ドイツ年間ゲーム大賞", False, 1979, _spieldesjahres),
    "kinderspiel": Award("ドイツ年間キッズゲーム大賞", False, 2001, _boku("spiel-des-jahres", "キッズ")),
    "nihonboardgame": Award("日本ボードゲーム大賞", False, 2002, _boku("japan-boardgame-prize")),
    "spielepreis": Award("ドイツゲーム賞", False, 1990, _boku("deutscher-spiele-preis")),
    "goldengeek": Award("ゴールデンギーク賞", False, 2006, _boku("golden-geek-awards")),
    "mensaselect": Award("メンサセレクト", False, 1990, _mensa),
    "jelly": Award("ジェリー大賞", False, 2016, _jelly),
    "kidsdesign": Award("キッズデザイン賞", False, 2007, _kidsdesign),
    "gooddesign": Award("グッドデザイン賞", False, 1990, _gooddesign),
    "moe": Award("MOE絵本屋さん大賞", True, 2008, _ehon("moe-ehonyasan-taisho")),
    "nihonehon": Award("日本絵本賞", True, 1995, _ehon("nippon-ehonsho")),
    "kodansha": Award("講談社絵本賞", True, 1970, _ehon("kodansha-ehonsho")),
    "bolognaragazzi": Award("ボローニャ・ラガッツィ賞", True, 2000, _ehon("bolognaragazzi-award")),
    "tsutaya": Award("TSUTAYAえほん大賞", True, 2020, _ehon("tsutaya-ehon-taisho")),
    "miraiya": Award("未来屋えほん大賞", True, 2017, _ehon("miraiya-ehon-taisho")),
    "libro": Award("リブロ絵本大賞", True, 2010, _ehon("libro-ehon-taisho")),
    "sekibunkan": Award("積文館グループ絵本大賞", True, 2014, _ehon("sekibunkan-group-ehon-taisho")),
    "kembuchi": Award("けんぶち絵本の里大賞", True, 1991, _ehon("kembuchi-ehon-no-sato-taisho")),
    "yochien": Award("ようちえん絵本大賞", True, 2010, _ehon("yochien-ehon-taisho")),
    "wakayama": Award("わかやま絵本大賞", True, 2013, _ehon("wakayama-ehon-taisho")),
    "shinjin": Award("書店員が選ぶ絵本新人賞", True, 2023, _ehon("shotenin-ga-erabu-ehon-shinjinsho")),
}


# ---------------------------------------------------------------- 写し

def load(key: str, repo_root: Optional[pathlib.Path] = None) -> dict[str, Any]:
    """無ければ空 (テスト・別のリポジトリ)。"""
    try:
        d = json.loads(((repo_root or REPO_ROOT) / REL_DIR / f"{key}.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        d = {}
    return {"checked_on": d.get("checked_on") or "", "rows": d.get("rows") or []}


def write(key: str, data: dict[str, Any], root: pathlib.Path) -> None:
    """1 件 1 行。増えた分だけが差分に出る。"""
    rows = ",\n".join("  " + json.dumps(r, ensure_ascii=False) for r in data["rows"])
    path = root / REL_DIR / f"{key}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes((f'{{\n "name": {json.dumps(AWARDS[key].name, ensure_ascii=False)},\n'
                      f' "checked_on": {json.dumps(data["checked_on"])},\n "rows": [\n{rows}\n ]\n}}\n').encode("utf-8"))


def merge(old: list[Row], new: list[Row]) -> tuple[list[Row], list[Any]]:
    """取り直した年は入れ替え、ほかの年は残す。急に減った年は前の分を残して、その年を返す。"""
    def by_year(rows: list[Row]) -> dict[Any, list[Row]]:
        out: dict[Any, list[Row]] = {}
        for r in rows:
            if r not in out.setdefault(r[0], []):
                out[r[0]].append(r)
        return out
    have, got, short = by_year(old), by_year(new), []
    for y, rows in got.items():
        if len(rows) >= KEEP_RATE * len(have.get(y) or ()):
            have[y] = rows
        else:
            short.append(y)
    return [r for y in sorted(have, key=str) for r in have[y]], short


def _getter(wait: float) -> Get:
    """同じ相手に続けて頼むので、間をあける。キッズデザイン賞の 2 頁目からは Cookie が要る。"""
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    opener.addheaders = [("User-Agent", "Mozilla/5.0"), ("Accept", "application/json, text/plain, */*")]

    def get(url: str) -> str:
        time.sleep(wait)
        with opener.open(url, timeout=30) as r:
            return r.read().decode("utf-8", errors="replace")
    return get


def update(repo_root: Optional[pathlib.Path] = None, *, everything: bool = False, only: Optional[str] = None,
           today: Optional[date] = None, get: Optional[Get] = None) -> tuple[bool, str]:
    """(全部取れたか, ひとこと)。取れなかった賞は前の写しのまま残り、次の回でまた見る。"""
    root, now, get = repo_root or REPO_ROOT, today or datetime.now(_JST).date(), get or _getter(0.3)
    said, bad = [], []
    for key, aw in AWARDS.items():
        data = load(key, root)
        if only not in (None, key) or (not everything and data["checked_on"]
                                       and (now - date.fromisoformat(data["checked_on"])).days < RECHECK_DAYS):
            continue
        whole = everything or not data["rows"]
        try:
            rows = aw.read(get, list(range(aw.first if whole else now.year - 1, now.year + 1)))
        except _FAILED as e:
            bad.append(f"{aw.name}: {type(e).__name__}")
            continue
        merged, short = merge(data["rows"], rows)
        if not rows or short:
            bad.append(f"{aw.name}: {'、'.join(map(str, short)) or '全部'} が前より少ない")
        else:
            data["checked_on"] = now.isoformat()
        if len(merged) != len(data["rows"]):
            said.append(f"{aw.name} {len(data['rows'])}→{len(merged)}")
        if rows:
            write(key, {**data, "rows": merged}, root)
    return not bad, "・".join(bad + said) or "新しい受賞は無い"


# ---------------------------------------------------------------- 印

@functools.lru_cache(maxsize=4)
def _marks(path: str) -> dict[str, Any]:
    try:
        d = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, json.JSONDecodeError) as e:
        raise RuntimeError(f"{path} を読めない: {e}") from e      # 黙って空にすると、全部の印が一度に消える
    return d.get("marks") or {}


def marks_of(asin: str, repo_root: Optional[pathlib.Path] = None) -> list[Row]:
    """この品の受賞 [賞, 年, 段階, シリーズか]。大賞・1 位を先に、あとは ``AWARDS`` の順、新しい順。"""
    order = list(AWARDS)
    rows = [m for m in _marks(str((repo_root or REPO_ROOT) / MARKS_PATH)).get(asin) or () if m[0] in AWARDS]
    return sorted(rows, key=lambda m: (not is_top(m[2]), order.index(m[0]), -year_no(m[1])))


def is_top(rank: str) -> bool:
    return bool(re.search(r"((?<!準)大賞|(?<!\d)1位)$", rank))


def year_no(year: Any) -> int:
    """2024 → 2024、「第13回」→ 13。並べるときだけに使う。"""
    return year if isinstance(year, int) else int(re.sub(r"\D", "", str(year)) or 0)


def forget() -> None:
    _marks.cache_clear()


def label(mark: Row) -> str:
    """「日本おもちゃ大賞2024 大賞」「グッド・トイ2021 受賞」「第13回リブロ絵本大賞 大賞」。"""
    key, year, rank, series = mark
    name = AWARDS[key].name
    head = f"{name}{year}" if isinstance(year, int) else f"{year}{name}"
    return f"{head} {rank or '受賞'}{'（シリーズ）' if series else ''}"


def main(argv: Optional[List[str]] = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cmd", choices=("update",))
    ap.add_argument("--all", action="store_true", help="初回から全部取り直す")
    ap.add_argument("--only", choices=tuple(AWARDS))
    a = ap.parse_args(argv)
    ok, said = update(everything=a.all, only=a.only)
    print("awards:", said, file=sys.stdout if ok else sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
