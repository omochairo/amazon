"""名前で探される店 (トイザらス・イオン・ビックカメラなど) の楽天店・Yahoo 店に、その商品があるかを JAN で確かめる。

なぜ要るか:
  キャラクター玩具の「どこで買える」ページには、店名 (トイザらス) を付けて探しに来る人がいる。
  横断検索 (fetch_cross_search.py) は検索結果の中央値の 1 件だけを選ぶので、転売の店が
  選ばれ、公式の店が在庫表に出ないことがある。店の楽天店・Yahoo 店に同じ JAN の
  商品があれば、お店の表に店名の行として出す (where_to_buy_format.build_store_rows)。

どの店を確かめるかは data/stores.yaml の find で決まる (店の名前とコードはここに書かない):
  - own : 1 店に 1 回聞く
      楽天  : IchibaItem/Search に shopCode=<店>・keyword=JAN・availability=0
      Yahoo : 商品検索 v3 に seller_id=<店>・jan_code=JAN (完全一致)
  - jan : 楽天全体に JAN で 1 回だけ聞き (店を絞らない・30 件)、返ってきた中から印の店を全部拾う。
      店を足しても問い合わせは増えない。30 件に入りきらない品では拾いこぼすことがあるので、
      そのとき見つからなかった店は「無い」と決めず、前の記録を残す (古くなれば表から消える)
  JAN の無い商品は確かめない (商品名で探すと別の商品を拾う)。
  同じ店の候補が複数返ったら、在庫があり価格の付いたものを優先する。
  横断検索ですでにトイザらスの出品が選ばれている ASIN も確かめる (その出品が消えた・
  品質の判定で隠れたときに出せるように)。在庫表で同じ店の行が重なるのは表示の側で防ぐ。

対象と周期:
  記事の date が where_to_buy_format.ROLLOUT_DATE 以降 (「どこで買える」型になりうる)
  で JAN のある ASIN。確かめていないもの・JAN が変わったものを先に、あとは古い順に
  対象数 / CYCLE_DAYS 件 (jan は JAN_CYCLE_DAYS)。買う店を探す検索で来るページ (page_priority.py) は、
  日付を問わず PRIORITY_AGE_DAYS 日ごとに先に確かめる。在庫表に出すのは確かめてから DISPLAY_MAX_AGE_DAYS 日以内のもの。

上限は refresh_shop_prices.py と同じ (楽天 1.2 秒・Yahoo 2.5 秒の開始間隔、429 は 65 秒
待って 1 回だけやり直し、続けばその店は打ち切り)。間隔は店ごとではなくモールごとに守る。同じキーを使うので、workflow では
refresh_shop_prices.py の後に順に動かす。

一時的な失敗 (通信エラー・401/403・429・5xx) では前の記録を変えない。

    python scripts/fetch_store_offers.py --write     # 本番 (data/raw/store_offers.json を書く)
    python scripts/fetch_store_offers.py --limit 5   # 既定は呼ぶだけで何も書かない
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import os
import pathlib
import re
import sys
import time
import urllib.parse
from datetime import datetime, timedelta, timezone

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import fetch_cross_search as fcs  # noqa: E402
import page_priority  # noqa: E402
import refresh_shop_prices as rsp  # noqa: E402
import store_list  # noqa: E402
from where_to_buy_format import ROLLOUT_DATE  # noqa: E402

logger = logging.getLogger("fetch_store_offers")

OUT_FILE = "store_offers.json"
CYCLE_DAYS = 10
MIN_AGE_DAYS = 9
DISPLAY_MAX_AGE_DAYS = 14

# 買う店を探す検索で来るページは先に、短い間隔で確かめる (navi-brain#301)。1 日の件数は、この分だけ増やす
# (増やさないと、ほかのページの 1 周が DISPLAY_MAX_AGE_DAYS に届いて表から消える)
PRIORITY_PAGES = 60
PRIORITY_AGE_DAYS = 3

# 1 店ずつ聞く店。key は store_offers.json の中の名前。
STORES = {s.key: {"shop": s.mall, "code": s.code}
          for s in store_list.load() if s.find == store_list.FIND_OWN}
# 楽天全体に JAN で 1 回聞いて拾う店 {店のコード: key}。いつ聞いたかは JAN_LANE の名前で ASIN ごとに残す。
JAN_STORES = {s.code: s.key for s in store_list.load() if s.find == store_list.FIND_JAN}
JAN_LANE = "rakuten_jan"
JAN_HITS = 30           # 楽天 API の上限
# 1 回の実行は 2026-12-26 に 9 分半 (上限 12 分)。楽天の問い合わせが増えるぶん、1 日の件数を少し減らす
JAN_CYCLE_DAYS = 12

FOUND, MISSING, FAILED, SKIPPED = rsp.FOUND, rsp.MISSING, rsp.FAILED, rsp.SKIPPED


# --- 店ごとの確かめ方 ----------------------------------------------------------------

def _rakuten_search(jan: str, keys: dict, **extra):
    """(outcome, 候補, 返ってこなかった出品があるか)。中古は除く。"""
    params = {
        "applicationId": keys["rakuten_app_id"],
        "accessKey": keys["rakuten_access_key"],
        # Ichiba の keyword は自由文検索。店が商品ページに書いた JAN のまま投げる
        # (fetch_cross_search の Stage0b と同じ)
        "keyword": jan,
        "availability": 0,
        "formatVersion": 2,
        **extra,
    }
    if keys.get("rakuten_aff_id"):
        params["affiliateId"] = keys["rakuten_aff_id"]
    status, body = rsp._request("rakuten_store_offer", rsp.ICHIBA_ITEM_URL,
                                params=params, headers=rsp._rakuten_headers())
    if rsp._is_failure(status, body):
        return FAILED, [], False
    if status == 404:
        return MISSING, [], False
    if status != 200:
        return SKIPPED, [], False
    raws = body.get("Items") or []
    items = [fcs._parse_rakuten_item(raw, is_books=False) for raw in raws]
    items = [i for i in items if i and not fcs._is_used_listing(i.get("title", ""))]
    total = body.get("count")
    return FOUND, items, len(raws) >= extra["hits"] or (isinstance(total, int) and total > len(raws))


def _of_store(items: list, code: str) -> list:
    return [i for i in items if str(i.get("itemCode", "")).startswith(code + ":")]


def check_rakuten_store(code: str, jan: str, keys: dict):
    outcome, items, _more = _rakuten_search(jan, keys, shopCode=code, hits=5)
    if outcome != FOUND:
        return outcome, None
    best = _best(_of_store(items, code))
    return (FOUND, best) if best else (MISSING, None)


def check_rakuten_jan(jan: str, keys: dict):
    """JAN_STORES を 1 回で確かめる。(outcome, {"items": {key: 出品}, "more": bool})。"""
    outcome, items, more = _rakuten_search(jan, keys, hits=JAN_HITS)
    if outcome not in (FOUND, MISSING):
        return outcome, None
    found = {key: best for code, key in JAN_STORES.items() if (best := _best(_of_store(items, code)))}
    return (FOUND if found else MISSING), {"items": found, "more": more}


def _best(cands: list):
    """在庫あり・価格ありを優先して 1 件 (同じ店に旧ページと現行ページが並ぶことがある)。"""
    if not cands:
        return None
    return min(cands, key=lambda it: (not rsp._positive_price(it),
                                      it.get("availability") == "outofstock"))


def check_yahoo_store(code: str, jan: str, keys: dict):
    params = {"appid": keys["yahoo_client_id"], "seller_id": code,
              "jan_code": fcs._to_ean13(jan), "results": 5}
    sid, pid = keys.get("vc_sid", ""), keys.get("vc_pid", "")
    if sid and pid:
        params["affiliate_type"] = "vc"
        params["affiliate_id"] = f"{fcs.VC_REFERRAL_BASE}?sid={sid}&pid={pid}&vc_url="
    status, body = rsp._request("yahoo_store_offer", fcs.YAHOO_SEARCH_URL, params=params)
    if rsp._is_failure(status, body):
        return FAILED, None
    if status != 200:
        return SKIPPED, None
    cands = []
    for hit in body.get("hits") or []:
        raw_url = hit.get("url", "")
        if rsp.yahoo_seller_id(raw_url) != code:
            continue
        if fcs._is_used_listing(hit.get("name", "")):
            continue
        if "valuecommerce.com" not in raw_url and sid and pid:
            raw_url = (f"{fcs.VC_REFERRAL_BASE}?sid={sid}&pid={pid}"
                       f"&vc_url={urllib.parse.quote(raw_url, safe='')}")
        cands.append({
            "title": hit.get("name", ""),
            "price": hit.get("price", 0),
            "url": raw_url,
            "availability": "outofstock" if hit.get("inStock") is False else "instock",
        })
    best = _best(cands)
    return (FOUND, best) if best else (MISSING, None)


def check(store_key: str, jan: str, keys: dict):
    if store_key == JAN_LANE:
        return check_rakuten_jan(jan, keys)
    st = STORES[store_key]
    fn = check_rakuten_store if st["shop"] == "rakuten" else check_yahoo_store
    return fn(st["code"], jan, keys)


# --- 結果の反映 --------------------------------------------------------------------

def apply_result(prev: dict | None, outcome: str, item: dict | None, jan: str, now_iso: str):
    """新しい記録を返す。一時的な失敗・飛ばしたものは前の記録のまま (None なら記録しない)。"""
    if outcome == FOUND and rsp._positive_price(item):
        return {
            "status": "found",
            "title": item.get("title", ""),
            "price": int(item["price"]),
            "availability": item.get("availability") or "instock",
            "url": item.get("url", ""),
            "jan": jan,
            "checked_at": now_iso,
        }
    if outcome == MISSING:
        return {"status": "missing", "jan": jan, "checked_at": now_iso}
    return prev


def apply_jan_result(rec: dict, outcome: str, result: dict | None, jan: str, now_iso: str) -> bool:
    """JAN_LANE の答えを ASIN の記録 rec に入れる。書き換えたら True。

    見つかった店だけを残す (店ごとの「無い」は書かない。店の数だけファイルが太るため)。
    """
    if outcome not in (FOUND, MISSING) or result is None:
        return False
    for key in JAN_STORES.values():
        item = result["items"].get(key)
        old = rec.get(key)
        if item:
            new = apply_result(old, FOUND, item, jan, now_iso)      # 値段の無い答えなら、前の記録のまま
            if new is not None:
                rec[key] = new
        elif old and (not result["more"] or old.get("jan") != jan):  # JAN が直ったら、前の JAN の商品は消す
            del rec[key]
    rec[JAN_LANE] = {"status": "checked", "jan": jan, "checked_at": now_iso}
    return True


# --- 対象 --------------------------------------------------------------------------

_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def collect_targets(articles_dir: pathlib.Path, per_asin_root: pathlib.Path,
                    rollout_date: str = ROLLOUT_DATE, always: frozenset = frozenset()) -> dict:
    """{ASIN: JAN}。記事の date がロールアウト日以降で JAN のあるもの。always の ASIN は日付を問わない。

    記事の date の新しい順に並べる (pick はまだ確かめていないものをこの順に取る)。
    店名で探される新作のキャラクター玩具を先に確かめるため。ASIN 順だと古い定番品から
    始まり、書き込みの初日も試し運転の 20 件も新作に届かない (2026-11-28 の試し運転)。
    """
    found = []
    if not articles_dir.exists():
        return {}
    for p in articles_dir.glob("*.json"):
        if p.stem.endswith(fcs._SIDECAR_SUFFIXES):
            continue
        m = fcs._ASIN_FROM_FILENAME.search(p.stem)
        if not m:
            continue
        try:
            art = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        date = str((art.get("date") if isinstance(art, dict) else "") or "")[:10]
        # 形の崩れた date (文字列の比較でロールアウト日より後に見え、先頭に並ぶ) は外す
        asin = m.group(1)
        if not _ISO_DATE.match(date) or (date < rollout_date and asin not in always):
            continue
        jan = fcs._load_jan_from_per_asin(per_asin_root, asin)
        if jan:
            found.append((date, asin, jan))
    found.sort(key=lambda t: (t[0], t[1]), reverse=True)
    return {asin: jan for _d, asin, jan in found}


def pick(records: dict, store_key: str, targets: dict, now: datetime,
         limit: int, min_age_days: float, first: list | tuple = ()) -> list:
    """確かめる ASIN を limit 件。

    first (先に確かめるページ) のうち PRIORITY_AGE_DAYS 日たったものが最初。1 日分
    (PRIORITY_PAGES / PRIORITY_AGE_DAYS 件) まで。次に、記録が無い・JAN が変わったもの
    (targets の並び＝記事の新しい順)、あとは確かめた日の古い順。
    """
    if first:
        cap = math.ceil(PRIORITY_PAGES / PRIORITY_AGE_DAYS)
        head = pick(records, store_key, {a: targets[a] for a in first if a in targets}, now, cap,
                    PRIORITY_AGE_DAYS - 0.5)        # 実行の時刻は毎日数時間ずれる
        rest = {a: j for a, j in targets.items() if a not in set(head)}
        return head + pick(records, store_key, rest, now, limit, min_age_days)
    cutoff = now - timedelta(days=min_age_days)
    new, old = [], []
    for asin, jan in targets.items():
        rec = (records.get(asin) or {}).get(store_key)
        if not rec or rec.get("jan") != jan:
            new.append(asin)
            continue
        ts = fcs._parse_iso(rec.get("checked_at") or "")
        if ts is not None and ts > cutoff:
            continue
        old.append((rec.get("checked_at") or "", asin))
    old.sort()
    return (new + [a for _ts, a in old])[:limit]


# --- 実行 --------------------------------------------------------------------------

def run(queues: dict, records: dict, targets: dict, keys: dict, *, deadline: float,
        dry_run: bool, now_iso: str, clock=time.monotonic, sleep=time.sleep,
        progress: dict | None = None) -> dict:
    """モールごとの間隔を守りながら交互に呼ぶ。records を書き換える (dry_run では変えない)。

    ``progress["applied"]`` に、記録を書き換えた件数を足す (途中で落ちても残る)。
    """
    progress = progress if progress is not None else {"applied": 0}
    interval = {"rakuten": rsp.RAKUTEN_INTERVAL, "yahoo": rsp.YAHOO_INTERVAL}
    shops = {k: "rakuten" if k == JAN_LANE else STORES[k]["shop"] for k in queues}
    next_at = {s: 0.0 for s in shops.values()}
    stats = {k: {} for k in queues}
    stopped = set()
    while True:
        live = [k for k in queues if queues[k] and shops[k] not in stopped]
        if not live:
            break
        # 同じモールの中では、残りの多い方から (片方だけ先に終えて、もう片方が時間切れになるのを防ぐ)
        key = min(live, key=lambda k: (next_at[shops[k]], -len(queues[k])))
        shop = shops[key]
        wait = next_at[shop] - clock()
        if wait > 0:
            sleep(wait)
        if clock() > deadline:
            logger.info("時間の上限に達したので残りは次回に回す")
            break
        asin = queues[key].pop(0)
        jan = targets[asin]
        next_at[shop] = clock() + interval[shop]
        try:
            outcome, item = check(key, jan, keys)
        except rsp.RateLimited:
            logger.warning(f"{key}: 429 が続いたので、この回の {shop} は打ち切る")      # 同じキーを使うのでモールごと
            stopped.add(shop)
            stats[key]["rate_limited"] = 1
            continue
        finally:
            next_at[shop] = max(next_at[shop], clock() + interval[shop])
        if key == JAN_LANE:
            price = {k: i.get("price") for k, i in item["items"].items()} if item else None
        else:
            price = item.get("price") if item else None
        if dry_run:
            logger.info(f"[dry-run] {key} {asin}: {outcome} ￥{price}")
        elif key == JAN_LANE:
            rec = records.get(asin) or {}
            if apply_jan_result(rec, outcome, item, jan, now_iso):
                records[asin] = rec
                progress["applied"] += 1
            logger.info(f"{key} {asin}: {outcome} ￥{price}")
        else:
            prev = (records.get(asin) or {}).get(key)
            new = apply_result(prev, outcome, item, jan, now_iso)
            if new is not None and new is not prev:
                records.setdefault(asin, {})[key] = new
                progress["applied"] += 1
            logger.info(f"{key} {asin}: {outcome} ￥{price}")
        stats[key][outcome] = stats[key].get(outcome, 0) + 1
    for k in queues:
        stats[k]["left"] = len(queues[k])
    return stats


def load(path: pathlib.Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save(path: pathlib.Path, data: dict) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")
    os.replace(tmp, path)


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--write", action="store_true",
                    help="store_offers.json を書く。付けなければ API を呼ぶだけで何も書かない")
    ap.add_argument("--limit", type=int, default=0, help="店ごとの件数 (0 = 対象数 / 10)")
    ap.add_argument("--max-minutes", type=float, default=12.0)
    ap.add_argument("--force", action="store_true", help="今日すでに実行していても動く")
    args = ap.parse_args(argv)

    raw = pathlib.Path("data/raw")
    out_path = raw / OUT_FILE
    now = datetime.now(timezone.utc)
    now_iso = now.isoformat()
    today_jst = now.astimezone(rsp.JST).date().isoformat()
    data = load(out_path)
    records = data.get("items") if isinstance(data.get("items"), dict) else {}
    dry_run = not args.write
    if not dry_run and not args.force and data.get("last_run_jst") == today_jst:
        logger.info(f"今日 ({today_jst}) はもう実行したので何もしない")
        return 0

    keys = {
        "rakuten_app_id": os.environ.get("RAKUTEN_APP_ID", ""),
        "rakuten_access_key": os.environ.get("RAKUTEN_ACCESS_KEY", ""),
        "rakuten_aff_id": os.environ.get("RAKUTEN_AFFILIATE_ID", ""),
        "yahoo_client_id": os.environ.get("YAHOO_CLIENT_ID", ""),
        "vc_sid": os.environ.get("VALUECOMMERCE_SID", ""),
        "vc_pid": os.environ.get("VALUECOMMERCE_PID", ""),
    }
    have_key = {
        "rakuten": bool(keys["rakuten_app_id"] and keys["rakuten_access_key"]),
        "yahoo": bool(keys["yahoo_client_id"]),
    }
    day = now.astimezone(rsp.JST).date()
    # 店を探す検索で来るページと、検索からよく読まれているページを半分ずつ (重なりは 1 回)
    first = page_priority.merged(page_priority.store_search_pages(PRIORITY_PAGES, day),
                                 page_priority.growing_pages(PRIORITY_PAGES, day))[:PRIORITY_PAGES]
    if not first:
        # 検索のデータが取れない日。止めずに、今までの順番で確かめる
        logger.warning("::warning::検索のデータが無い・古いので、先に確かめるページを選べない")
    targets = collect_targets(pathlib.Path("data/articles"), raw / "per_asin",
                              always=frozenset(first) | records.keys())     # 一度確かめた古い記事の記録は残して巡回を続ける

    queues = {}
    lanes = {key: (st["shop"], CYCLE_DAYS) for key, st in STORES.items()}
    if JAN_STORES:
        lanes[JAN_LANE] = ("rakuten", JAN_CYCLE_DAYS)
    for key, (shop, cycle) in lanes.items():
        if not have_key[shop]:
            logger.warning(f"{key}: 鍵が無いので飛ばす")
            continue
        limit = args.limit or math.ceil(len(targets) / cycle)
        queues[key] = pick(records, key, targets, now, limit, MIN_AGE_DAYS,
                           () if args.limit else first)     # 件数を決めた試し運転には足さない
        logger.info(f"{key}: 対象 {len(targets)} 件・今回 {len(queues[key])} 件 (先に確かめるページの候補 {len(first)} 件)")

    deadline = time.monotonic() + args.max_minutes * 60
    stats = {}
    progress = {"applied": 0}
    try:
        stats = run(queues, records, targets, keys, deadline=deadline,
                    dry_run=dry_run, now_iso=now_iso, progress=progress)
    finally:
        # 1 件も確かめられなかった回 (鍵なし・全部失敗) は書かない。書くと実行日が残り、
        # 同じ日のもう 1 回 (01-fetch-products は 1 日 2 回) でやり直せなくなる
        if not dry_run and progress["applied"]:
            # 記事の対象から外れた ASIN と、一覧に無い店の記録は消す
            known = {s.key for s in store_list.load()} | {JAN_LANE}
            for asin in list(records):
                if asin not in targets or not isinstance(records[asin], dict):
                    del records[asin]
                    continue
                for key in list(records[asin]):
                    if key not in known:
                        del records[asin][key]
                if not records[asin]:
                    del records[asin]
            save(out_path, {"last_run_jst": today_jst, "last_run_at": now_iso,
                            "stats": stats, "items": records})
    found = {k: sum(1 for r in records.values() if (r.get(k) or {}).get("status") == "found")
             for k in [*STORES, *JAN_STORES.values()]}
    logger.info(f"結果 {stats}・見つかっている件数 {found}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
