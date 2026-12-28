"""会社の実績と受賞を確かめるための公式の名簿 (navi-brain#293)。

  members  日本玩具協会の会員 (https://toys.or.jp/kaiin/)
  goodtoy  グッド・トイの受賞おもちゃ (https://goodtoy.jp/archive/<年>/) [年, 商品名, 会社名]

``data/official_lists.json`` に写しを置き、突き合わせは maker_evidence.py がする。売り手の書いた「受賞」だけで
数えると、商品名に受賞と書く売り手の品だけに印が付く (2026-12-28 に数えると、公式の一覧に載っている品のうち
印が付いていたのは 4 分の 1 だった)。

  python scripts/official_lists.py update            # 前に見てから 30 日たっていれば、会員と直近 2 年分を取り直す
  python scripts/official_lists.py update --all      # 2000 年から全部取り直す (決まりを変えたときだけ)

取れなかった・急に減ったときは、前の写しを残す。日本おもちゃ大賞の過去の一覧は、文字で読める形で公開されていない。
"""
from __future__ import annotations

import argparse
import html
import http.client
import json
import pathlib
import re
import sys
import time
import urllib.request
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
REL_PATH = pathlib.Path("data") / "official_lists.json"
MEMBERS_URL = "https://toys.or.jp/kaiin/"
GOODTOY_URL = "https://goodtoy.jp/archive/{year}/"
GOODTOY_FIRST = 2000
RECHECK_DAYS = 30
MIN_MEMBERS = 100          # 2026-12 は 183 社。これより少なければページの形が変わったとみなす
MIN_GOODTOY = 10           # 1 年で 15〜63 点
_JST = timezone(timedelta(hours=9))
_FAILED = (OSError, http.client.HTTPException)
_LEGAL = re.compile(r"\((?:株|有|同|一社|一財)\)|（(?:株|有|同)）")


def _text(s: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", s or "")).split())


def parse_members(page: str) -> list[str]:
    """「(株)アーテック」のように、会社の種類が付いた短い文字だけを拾う。"""
    page = re.sub(r"<(script|style)\b.*?</\1>|<!--.*?-->", "", page, flags=re.S)
    names = (_text(s) for s in re.findall(r">([^<>]{2,40})<", page))
    return sorted({n for n in names if _LEGAL.search(n)})


def parse_goodtoy(page: str, year: int) -> list[list[Any]]:
    page = re.sub(r"<!--.*?-->", "", page, flags=re.S)
    rows = [[year, _text(a), _text(b)] for a, b in
            re.findall(r"<h4[^>]*>(.*?)</h4>\s*(?:<p[^>]*>(.*?)</p>)?", page, re.S)]
    return [r for r in rows if r[1] and r[2]]      # 会社名の無い見出しは、画面の使い方の案内


def load(repo_root: pathlib.Path | None = None) -> dict[str, Any]:
    """写し。無ければ空 (テスト・別のリポジトリ)。"""
    path = (repo_root or REPO_ROOT) / REL_PATH
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        data = {}
    return {"checked_on": data.get("checked_on") or "", "members": data.get("members") or [],
            "goodtoy": data.get("goodtoy") or []}


def _get(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as r:  # noqa: S310 — 上の 2 つの公式ページだけ
        return r.read().decode("utf-8", errors="replace")


def update(repo_root: pathlib.Path | None = None, *, every_year: bool = False, today: date | None = None,
           get: Callable[[str], str] = _get, wait: float = 0.5) -> tuple[bool, str]:
    """(全部取れたか, ひとこと)。"""
    root = repo_root or REPO_ROOT
    now, data = today or datetime.now(_JST).date(), load(root)
    if data["checked_on"] and not every_year and (now - date.fromisoformat(data["checked_on"])).days < RECHECK_DAYS:
        return True, "まだ新しい"
    problems = []
    try:
        members = parse_members(get(MEMBERS_URL))
        if len(members) >= max(MIN_MEMBERS, 0.7 * len(data["members"])):
            data["members"] = members
        else:
            problems.append(f"会員が {len(members)} 社しか読めない")
    except _FAILED as e:
        problems.append(f"会員: {type(e).__name__}")
    years = range(GOODTOY_FIRST if every_year else now.year - 1, now.year + 1)
    for year in years:
        time.sleep(wait)
        had = [r for r in data["goodtoy"] if r[0] == year]
        try:
            rows = parse_goodtoy(get(GOODTOY_URL.format(year=year)), year)
        except _FAILED as e:
            if year < now.year or had:      # 今年の分は、発表の前ならページが無い
                problems.append(f"グッド・トイ {year}: {type(e).__name__}")
            continue
        if len(rows) >= max(MIN_GOODTOY, 0.7 * len(had)):
            data["goodtoy"] = sorted([r for r in data["goodtoy"] if r[0] != year] + rows)
        elif had or year < now.year:
            problems.append(f"グッド・トイ {year}: {len(rows)} 件しか読めない")
    if not problems:
        data["checked_on"] = now.isoformat()      # 取れなかった日は、次の回でまた見る
    write(data, root)
    return not problems, "・".join(problems) or f"会員 {len(data['members'])} 社、グッド・トイ {len(data['goodtoy'])} 件"


def write(data: dict[str, Any], root: pathlib.Path) -> None:
    """1 件 1 行。増えた分だけが差分に出る。"""
    def rows(v: list[Any]) -> str:
        return "[\n" + ",\n".join("  " + json.dumps(x, ensure_ascii=False) for x in v) + "\n ]" if v else "[]"
    text = (f'{{\n "checked_on": {json.dumps(data["checked_on"])},\n "goodtoy": {rows(data["goodtoy"])},\n'
            f' "members": {rows(data["members"])}\n}}\n')
    (root / REL_PATH).write_bytes(text.encode("utf-8"))


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cmd", choices=("update",))
    ap.add_argument("--all", action="store_true", help="2000 年から全部取り直す")
    a = ap.parse_args(argv)
    ok, said = update(every_year=a.all)
    print("official_lists:", said, file=sys.stdout if ok else sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
