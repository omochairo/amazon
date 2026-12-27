"""楽天・Yahoo!ショッピングの売れ筋を、カテゴリごとに 1 日 1 回集める。

  python3 scripts/private_analytics.py pull
  python3 scripts/fetch_shop_rankings.py            # data/shop_rankings/day-NN.json を書く (14 日で一巡)
  python3 scripts/private_analytics.py push -m "..."

- 集めるカテゴリは private の置き場の ``data/shop_rankings/targets.json`` に書く (この public リポジトリには書かない)。
  形: {"rakuten": [{"id": "<genreId>", "pages": 2}], "yahoo": [{"id": "<category_id>", "hits": 50}],
       "yahoo_words": [{"id": "<category_id>", "hits": 100}]}
- 結果も private の置き場に置く (scripts/private_analytics.py の PRIVATE_PATHS)。
  ログに出すのは件数だけ。商品名・検索語・カテゴリの番号は出さない (public の Actions のログは全世界に見える)
- 楽天は RAKUTEN_APP_ID / RAKUTEN_ACCESS_KEY、Yahoo は YAHOO_CLIENT_ID。どちらかの店が丸ごと取れないか、
  全体の 2 割を超えて失敗したら非ゼロで終わる (黙って空のデータを積まない)。取れた分は書く
"""
from __future__ import annotations

import datetime
import json
import os
import pathlib
import sys
import time

import requests

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "data" / "shop_rankings"
JST = datetime.timezone(datetime.timedelta(hours=9))
RAKUTEN_URL = "https://openapi.rakuten.co.jp/ichibaranking/api/IchibaItem/Ranking/20220601"
YAHOO_ITEMS_URL = "https://shopping.yahooapis.jp/ShoppingWebService/V1/highRatingTrendRanking"
YAHOO_WORDS_URL = "https://shopping.yahooapis.jp/ShoppingWebService/V2/queryRanking"
SITE = "https://github.com/omochairo/amazon"
TITLE_MAX = 120
MAX_FAIL_RATE = 0.2
SLOTS = 14
TRIES = 3
GIVE_UP = 3      # 続けてこの回数だめなら、その店はもう呼ばない (1 回の失敗に最長 72 秒かかり、55 回分は job の 15 分に入らない)


class Client:
    """1 つの API。間隔をあけて呼び、429・5xx・通信の失敗だけやり直す。"""

    def __init__(self, base: dict, headers: dict, interval: float, session=None, sleep=time.sleep, clock=time.monotonic):
        self.base, self.headers, self.interval = base, headers, interval
        self.session, self.sleep, self.clock = session or requests, sleep, clock
        self.last = None
        self.fails = 0

    def get(self, url: str, **params) -> dict | None:
        if self.fails >= GIVE_UP:
            return None
        res = self._get(url, params)
        self.fails = self.fails + 1 if res is None else 0
        return res

    def _get(self, url: str, params: dict) -> dict | None:
        for n in range(1, TRIES + 1):
            if self.last is not None:
                self.sleep(max(0.0, self.interval - (self.clock() - self.last)))
            self.last = self.clock()
            try:
                r = self.session.get(url, params={**self.base, **params}, headers=self.headers, timeout=20)
                code = r.status_code
                if code == 200:
                    body = r.json()
                    if isinstance(body, dict):
                        return body
                    code = "形が違う"
            except (requests.RequestException, ValueError) as e:
                code = type(e).__name__      # 例外の文は URL (鍵が入る) を含むので出さない
            print("  %d 回目: %s" % (n, code), file=sys.stderr)
            if isinstance(code, int) and code != 429 and code < 500:
                return None
            if n < TRIES:
                self.sleep(4 * n)
        return None


def rakuten_items(client: Client, genre: str, page: int) -> list[dict] | None:
    res = client.get(RAKUTEN_URL, genreId=genre, page=page)
    if res is None:
        return None
    out = []
    for it in res.get("Items") or []:
        it = it.get("Item", it)
        if it.get("itemCode") and it.get("itemName"):
            out.append({"rank": it.get("rank"), "code": it["itemCode"], "title": it["itemName"][:TITLE_MAX],
                        "price": it.get("itemPrice"), "reviews": it.get("reviewCount")})
    return out


def yahoo_items(client: Client, category: str, hits: int) -> list[dict] | None:
    res = client.get(YAHOO_ITEMS_URL, genre_category_id=category, limit=hits)
    if res is None:
        return None
    out = []
    for r in (res.get("high_rating_trend_ranking") or {}).get("ranking_data") or []:
        info, shop = r.get("item_information") or {}, (r.get("seller") or {}).get("id")
        if info.get("code") and info.get("name") and shop:      # 商品番号は店の中でだけ一意
            out.append({"rank": r.get("rank"), "code": "%s:%s" % (shop, info["code"]), "title": info["name"][:TITLE_MAX],
                        "price": info.get("regular_price"), "reviews": (r.get("review") or {}).get("count")})
    return out


def yahoo_words(client: Client, category: str, hits: int) -> list[dict] | None:
    res = client.get(YAHOO_WORDS_URL, category_id=category, type="ranking", hits=hits)
    if res is None:
        return None
    rows = (res.get("keyword_ranking") or {}).get("ranking_data") or []
    return [{"rank": r.get("rank"), "word": r["query"], "before": r.get("pre_rank")} for r in rows if r.get("query")]


def collect(targets: dict, rakuten: Client | None, yahoo: Client | None) -> tuple[dict, dict]:
    """(書き出す中身, {店: [成功, 失敗]})。クライアントが None の店は、頼んだ数だけ失敗に数える。"""
    jobs = [("rakuten", str(t["id"]), page) for t in targets.get("rakuten") or [] for page in range(1, int(t.get("pages", 1)) + 1)]
    jobs += [("yahoo", str(t["id"]), int(t.get("hits", 50))) for t in targets.get("yahoo") or []]
    jobs += [("yahoo_words", str(t["id"]), int(t.get("hits", 100))) for t in targets.get("yahoo_words") or []]
    run = {"rakuten": rakuten_items, "yahoo": yahoo_items, "yahoo_words": yahoo_words}
    data: dict = {k: {} for k in run}
    count = {k: [0, 0] for k in run}
    for kind, cid, arg in jobs:
        client = rakuten if kind == "rakuten" else yahoo
        rows = run[kind](client, cid, arg) if client else None
        ok = bool(rows)          # 空の答えも失敗に数える (仕様が変わると 200 のまま中身が空になる)
        count[kind][0 if ok else 1] += 1
        if ok:
            data[kind].setdefault(cid, []).extend(rows)
    return data, count


def problems(count: dict) -> list[str]:
    out = ["%s は %d 回とも取れなかった" % (k, bad) for k, (ok, bad) in count.items() if bad and not ok]
    total, bad = sum(sum(v) for v in count.values()), sum(v[1] for v in count.values())
    out += ["%s のカテゴリが一覧に無い (targets.json の書き間違い)" % k for k, v in count.items() if total and not sum(v)]
    if total and bad / total > MAX_FAIL_RATE:
        out.append("%d 回のうち %d 回失敗した" % (total, bad))
    return out if total else ["集めるカテゴリが 1 つも無い"]


def slot(day: datetime.date) -> str:
    """日付ごとの置き場の名前。SLOTS 日で同じ名前に戻り、古い日の中身を上書きする。

    private_analytics.push は消したファイルを置き場に伝えないので、日付の名前にすると増え続ける。"""
    return "day-%02d.json" % (day.toordinal() % SLOTS)


def main() -> int:
    path = OUT_DIR / "targets.json"
    if not path.is_file():
        print("::error::集めるカテゴリの一覧が無い (先に private_analytics.py pull)")
        return 1
    targets = json.loads(path.read_text(encoding="utf-8"))
    env = {k: os.environ.get(k, "").strip() for k in ("RAKUTEN_APP_ID", "RAKUTEN_ACCESS_KEY", "YAHOO_CLIENT_ID")}
    rakuten = Client({"applicationId": env["RAKUTEN_APP_ID"], "accessKey": env["RAKUTEN_ACCESS_KEY"], "formatVersion": 2},
                     {"Referer": SITE, "Origin": SITE}, 1.4) if env["RAKUTEN_APP_ID"] and env["RAKUTEN_ACCESS_KEY"] else None
    yahoo = Client({"appid": env["YAHOO_CLIENT_ID"]}, {}, 1.2) if env["YAHOO_CLIENT_ID"] else None
    now = datetime.datetime.now(JST)
    data, count = collect(targets, rakuten, yahoo)
    for kind, (ok, bad) in count.items():
        print("%s: 成功 %d 回・失敗 %d 回・%d 件" % (kind, ok, bad, sum(map(len, data[kind].values()))))
    if any(data.values()):
        text = json.dumps({"date": now.date().isoformat(), "at": now.isoformat(timespec="seconds"), **data}, ensure_ascii=False,
                          separators=(",", ":"))
        (OUT_DIR / slot(now.date())).write_text(text + "\n", encoding="utf-8")
    bad = problems(count)
    for b in bad:
        print("::error::" + b)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
