"""紙の絵本の試し (navi-brain#278) の対象の本を読む。

紙の本の ASIN は ISBN-10 (数字 10 桁、末尾は X もある) で、記事の道具の多くは ``B0...`` しか
受け付けない。全体の正規表現を広げると自動の候補選びに一般の本が入ってしまうので、
data/picture_book_trial.yaml に書いた本だけを、必要な入口で通す。
読めないときは空 (= 試しが無いのと同じ動き) にする。
"""
from __future__ import annotations

import functools
import pathlib
import re
import sys

import yaml

PATH = pathlib.Path(__file__).resolve().parent.parent / "data" / "picture_book_trial.yaml"
POOL = "picture-book-trial"  # 出自台帳 (asin_origin.jsonl) の pool。おもちゃの記事と比べるときの目印
ISBN10_RE = re.compile(r"^[0-9]{9}[0-9X]$")
_ARTICLE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}-([0-9]{9}[0-9X])\.json$")


@functools.lru_cache(maxsize=None)
def _load(path: str) -> dict[str, dict]:
    try:
        rows = (yaml.safe_load(pathlib.Path(path).read_text(encoding="utf-8")) or {}).get("books") or []
        return {r["asin"]: r for r in rows
                if isinstance(r, dict) and isinstance(r.get("asin"), str) and ISBN10_RE.match(r["asin"])}
    except Exception as e:  # noqa: BLE001 — 試しの一覧が壊れても本流は止めない
        print(f"warning: picture book trial list unreadable: {e}", file=sys.stderr)
        return {}


def asins() -> tuple[str, ...]:
    """試しの本の ASIN (一覧の順)。"""
    return tuple(_load(str(PATH)))


def is_trial(asin) -> bool:
    return isinstance(asin, str) and asin in asins()


def search_query(asin) -> str:
    """出典を探す検索語。「くだもの」「ぴょーん」のような題だけでは無関係のページが混ざるので「絵本」を足す。

    試しの本でなければ空文字 (呼び出し側は商品名から作る)。
    """
    title = _book(asin).get("title")
    return f"{title} 絵本" if title else ""


def _book(asin) -> dict:
    return _load(str(PATH)).get(asin, {}) if isinstance(asin, str) else {}


def isbn13(asin: str) -> str:
    body = "978" + asin[:9]
    return body + str(-sum(int(c) * (3 if i % 2 else 1) for i, c in enumerate(body)) % 10)


_GAP = r"[\s\u3000・=＝-]*"  # 「いない いない ばあ」「978-4-8340-0082-5」のような書き方の揺れ
SHORT_TITLE = 6


def page_excerpt(asin: str, text: str) -> tuple[str, list[str]]:
    """ページの本文から (抜粋, 出た語)。語は一覧の題・作者・出版社・ISBN-13 の書き方で返す。

    おもちゃ用の source_pages.identity_tokens はカタカナ・漢字・英字の語しか拾わず、ひらがなの題では
    出典が全部落ちるので、本は一覧の語で確かめる。
    """
    import source_pages
    b = _book(asin)
    found = {}
    for word in [b.get("title"), isbn13(asin), *(b.get("authors") or []), b.get("publisher")]:
        m = re.search(_GAP.join(map(re.escape, str(word))), text or "") if word else None
        if m:
            found[str(word)] = m.group(0)
    snip, _ = source_pages.excerpt(text or "", list(found.values()))
    return snip, list(found)


def is_about_book(asin: str, hits) -> bool:
    """出た語から、その本のページと言えるか。ISBN-13 か、題と作者。長い題なら題と出版社でもよい。

    「くだもの」「ぴょーん」のような短い題は、同じ出版社の別の本のページにも出るので作者まで求める。
    """
    b, hits = _book(asin), set(hits or [])
    title = b.get("title")
    if not title:
        return False
    if isbn13(asin) in hits:
        return True
    names = set(b.get("authors") or [])
    if len(title) >= SHORT_TITLE:
        names.add(b.get("publisher"))
    return title in hits and bool(names & hits)


def without_article(articles_dir="data/articles") -> list[str]:
    """まだ記事の無い試しの本 (一覧の順)。"""
    done = {m.group(1) for p in pathlib.Path(articles_dir).glob("*.json") if (m := _ARTICLE_RE.match(p.name))}
    return [a for a in asins() if a not in done]
