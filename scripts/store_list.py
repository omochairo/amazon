"""お店の一覧 (data/stores.yaml) を読む。店の名前・コードはここ以外に書かない。

使うのは 3 か所:
  - fetch_store_offers.py   どの店に聞きに行くか (find)
  - where_to_buy_format.py  お店の表の行
  - build_post.py           価格カードの「どこのお店の出品か」
"""
from __future__ import annotations

import functools
import pathlib
import urllib.parse
from dataclasses import dataclass

import yaml

PATH = pathlib.Path(__file__).resolve().parent.parent / "data" / "stores.yaml"

MALLS = {"rakuten": "楽天市場", "yahoo": "Yahoo!ショッピング"}
_HOSTS = {"rakuten": "item.rakuten.co.jp", "yahoo": "store.shopping.yahoo.co.jp"}
FIND_OWN, FIND_JAN = "own", "jan"


@dataclass(frozen=True)
class Store:
    key: str
    name: str
    mall: str = ""
    code: str = ""
    find: str = ""
    words: tuple[str, ...] = ()

    @property
    def label(self) -> str:
        """表に出す名前。モールの店はどのモールかも書く (同じ店が両方に出していることがある)。"""
        return f"{self.name}（{MALLS[self.mall]}店）" if self.mall else self.name


def parse(raw: object) -> tuple[Store, ...]:
    """書き間違いは黙って飛ばさず、ここで止める (店が表から消えても気づけないため)。"""
    out: list[Store] = []
    for row in (raw or {}).get("stores") or []:
        s = Store(**{**row, "words": tuple(row.get("words") or ())})
        if s.mall and (s.mall not in MALLS or not s.code):
            raise ValueError(f"stores.yaml: {s.key} の mall / code が正しくない")
        if s.find not in ("", FIND_OWN, FIND_JAN):
            raise ValueError(f"stores.yaml: {s.key} の find は own / jan / なし")
        if s.find == FIND_JAN and s.mall != "rakuten":
            raise ValueError(f"stores.yaml: {s.key} の find: jan は楽天の店だけ")
        out.append(s)
    keys = [s.key for s in out]
    if len(set(keys)) != len(keys):
        raise ValueError("stores.yaml: key が重なっている")
    return tuple(out)


@functools.lru_cache(maxsize=1)
def load() -> tuple[Store, ...]:
    return parse(yaml.safe_load(PATH.read_text(encoding="utf-8")))


def unwrapped_url(url: str) -> str:
    """楽天 hb.afl の pc=・VC の vc_url= の包みを外した URL。"""
    parsed = urllib.parse.urlparse(url or "")
    key = {"hb.afl.rakuten.co.jp": "pc", "ck.jp.ap.valuecommerce.com": "vc_url"}.get(parsed.netloc.lower())
    if key:
        inner = urllib.parse.parse_qs(parsed.query).get(key)
        if inner:
            return inner[0]
    return url or ""


def store_of(url: str, stores: tuple[Store, ...] | None = None) -> Store | None:
    """出品の URL が一覧の店のものなら、その店。"""
    parsed = urllib.parse.urlparse(unwrapped_url(url))
    code = parsed.path.strip("/").split("/")[0]
    if not code:
        return None
    return next((s for s in (load() if stores is None else stores)
                 if s.mall and s.code == code and _HOSTS[s.mall] == parsed.netloc.lower()), None)
