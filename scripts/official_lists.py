"""日本玩具協会の会員の名簿 (https://toys.or.jp/kaiin/) の写し (navi-brain#293)。

``data/official_lists.json`` に置き、会社の実績として maker_evidence.py が使う。賞の一覧は awards.py が持つ。

  python scripts/official_lists.py update            # 前に見てから 30 日たっていれば取り直す

取れなかった・急に減ったときは、前の写しを残す。
"""
from __future__ import annotations

import argparse
import html
import http.client
import json
import pathlib
import re
import sys
import urllib.request
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
REL_PATH = pathlib.Path("data") / "official_lists.json"
MEMBERS_URL = "https://toys.or.jp/kaiin/"
RECHECK_DAYS = 30
MIN_MEMBERS = 100          # 2026-12 は 183 社。これより少なければページの形が変わったとみなす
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


def load(repo_root: pathlib.Path | None = None) -> dict[str, Any]:
    """写し。無ければ空 (テスト・別のリポジトリ)。"""
    path = (repo_root or REPO_ROOT) / REL_PATH
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        data = {}
    return {"checked_on": data.get("checked_on") or "", "members": data.get("members") or []}


def _get(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as r:  # noqa: S310 — 上の公式ページだけ
        return r.read().decode("utf-8", errors="replace")


def update(repo_root: pathlib.Path | None = None, *, today: date | None = None,
           get: Callable[[str], str] = _get) -> tuple[bool, str]:
    """(取れたか, ひとこと)。"""
    root = repo_root or REPO_ROOT
    now, data = today or datetime.now(_JST).date(), load(root)
    if data["checked_on"] and (now - date.fromisoformat(data["checked_on"])).days < RECHECK_DAYS:
        return True, "まだ新しい"
    try:
        members = parse_members(get(MEMBERS_URL))
    except _FAILED as e:
        return False, f"会員: {type(e).__name__}"      # 日付を進めないので、次の回でまた見る
    if len(members) < max(MIN_MEMBERS, 0.7 * len(data["members"])):
        return False, f"会員が {len(members)} 社しか読めない"
    write({"checked_on": now.isoformat(), "members": members}, root)
    return True, f"会員 {len(members)} 社"


def write(data: dict[str, Any], root: pathlib.Path) -> None:
    """1 社 1 行。増えた分だけが差分に出る。"""
    rows = ",\n".join("  " + json.dumps(x, ensure_ascii=False) for x in data["members"])
    (root / REL_PATH).write_bytes(
        f'{{\n "checked_on": {json.dumps(data["checked_on"])},\n "members": [\n{rows}\n ]\n}}\n'.encode("utf-8"))


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cmd", choices=("update",))
    ap.parse_args(argv)
    ok, said = update()
    print("official_lists:", said, file=sys.stdout if ok else sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
