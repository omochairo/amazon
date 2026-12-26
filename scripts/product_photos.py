"""商品写真を取ってきて、記事の書き手 (agy) が直接見られる場所に置く (navi-brain#287)。

書き手に届く文字の材料は少なく、遊び方の肝が抜けた記事になることがある。写真には部品・遊ぶ場面・
箱の説明が写っているので、書くときに 1 回だけ見せる。写真は無くても記事は書けるので、取れない
写真は黙って飛ばし、1 枚も取れなければ空のリストを返す (呼び出し側は今までどおり写真なしで書く)。
"""
from __future__ import annotations

import io
import re
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

MAX_PHOTOS = 5
MAX_SIDE = 1000
MAX_BYTES = 5_000_000
TIMEOUT_S = 10
TOTAL_S = 30          # 1 商品で待つ上限。超えたら、それまでに取れた分だけで書く
HOSTS = {"m.media-amazon.com", "images-na.ssl-images-amazon.com", "images-fe.ssl-images-amazon.com"}
_SIZE_RE = re.compile(r"\._SL\d+_(?=\.)")


def photo_urls(item, limit=MAX_PHOTOS):
    """amazon.json の商品から写真の URL (先頭から limit 件・重複なし・Amazon の画像ホストだけ)。"""
    item = item if isinstance(item, dict) else {}
    images = item.get("images")
    out, seen = [], set()
    for u in (images if isinstance(images, list) and images else [item.get("image")]):
        try:
            parts = urlsplit(u) if isinstance(u, str) else None
            ok = parts is not None and parts.scheme == "https" and parts.hostname in HOSTS
        except ValueError:
            ok = False
        key = _SIZE_RE.sub("", u) if ok else ""  # 大きさ違いの同じ写真は 1 枚に数える
        if ok and key not in seen:
            seen.add(key)
            out.append(u)
    return out[:max(0, limit)]


def _get(url):
    import requests
    with requests.get(url, timeout=TIMEOUT_S, stream=True, allow_redirects=False) as r:
        if r.status_code != 200:
            return b""
        data = b""
        started = time.monotonic()
        for chunk in r.iter_content(65536):
            data += chunk
            # timeout は読み込みの間隔にしか効かないので、少しずつ届く応答は合計でも切る
            if len(data) > MAX_BYTES or time.monotonic() - started > TIMEOUT_S:
                return b""
        return data


def fetch(item, dest, limit=MAX_PHOTOS, get=None, clock=time.monotonic):
    """写真を dest に photo1.jpg … として置き、パスのリストを返す。前の商品の写真は先に消す。"""
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    for old in dest.glob("photo*.jpg"):
        old.unlink()
    get = get or _get
    started = clock()
    paths = []
    for url in photo_urls(item, limit):
        if clock() - started > TOTAL_S:
            break
        try:
            # 細かい文字を読めるよう大きめの版を先に。無ければ元の URL
            big = _SIZE_RE.sub(f"._SL{MAX_SIDE}_", url)
            data = get(big)
            if not data and big != url and clock() - started <= TOTAL_S:
                data = get(url)
            if not data:
                continue
            from PIL import Image
            with Image.open(io.BytesIO(data)) as im:
                im = im.convert("RGB")
                im.thumbnail((MAX_SIDE, MAX_SIDE))
                path = dest / f"photo{len(paths) + 1}.jpg"
                im.save(path, "JPEG", quality=90)
        except Exception as e:  # noqa: BLE001  写真は無くても書ける
            print(f"warning: photo skipped: {type(e).__name__}", file=sys.stderr)
            continue
        paths.append(path)
    return paths
