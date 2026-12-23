"""同じ商品の別出品を、記事レーンの候補選びの前に外す (navi-brain#211 R0)。

なぜ: 記事レーンの候補選び (article_pick) は、既にある記事と同じ ASIN しか外していない。
同じ商品が別の ASIN (出品者違い・再出品) で候補に来ると、もう 1 本の記事になり、
同じ検索語に 2 ページが並んで食い合う (たまごっちパラダイス・ボルメテウスの書は
後から転送と blocklist で片づけた)。

判定 (どちらか一方で同じ商品とみなす。わざと厳しくしている):
- JAN が同じ
- Amazon の商品名を ``series_siblings.normalize_name`` で正規化して、完全に同じ (8 文字以上)

部分一致はしない。「シャインアルカナロッド」と「ミニチュアコレクション シャインアルカナロッド」、
「ジェリーブロックス ベーシック 20 ピース」と「のりものセット 35 ピース」は別の商品 (型違い) で、
型違いは記事を分けて、選び方の節の早見表 (L3) でつなぐ。

商品名と JAN は ``data/raw/per_asin/<ASIN>/amazon.json`` の item から読む。無ければ記事の
product.name_full (商品名だけ) を使う。読めないものは判定しない (pick を止めない)。

色違い・柄違い・香り違いと表記違い (Gemini Decision 1、K8 だけ):
  K の方針 (2026-12-10): 色・柄・香りだけが違う出品は同じ商品として記事を 1 本にする
  (型・ピース数・キャラクター・絵柄・セット内容・サイズ・詰め替え用が違えば別の商品のまま)。
  JAN では見分けられない (ノーブランドは色違いでも JAN がばらばらで、名前が同じで JAN が違う
  組が 156 群ある)。名前の完全一致も「ボリー 黄」と「ボリー 赤」を別にする。
  そこで、上の 2 つで決まらず、既存記事 (と同じ回で先に残した候補) に商品名の似かた
  (``series_siblings.similarity``) が ``DECISION_MIN_SIMILARITY`` 以上のものがあるときだけ、
  判定専用の Gemini Decision 1 に「同じ商品として 1 本にまとめるべきか」を聞く。
  2026-12-10 の試験: 規則で捕まらず似かた 0.5 以上の 1,044 組から 100 組 (Claude がラベル:
  同じ 8・別 80・不明 12) で、確率 0.6 以上が同じ 7/8・別を同じと誤る 0/80。別の商品の最高は
  0.46 (絵柄違いのパズル)。
  型番が同じ組は、似かたが下限に届かなくても聞く (``model_stems``)。「QX-5078-V」と「QX-5078-LB」、
  「NT010」と「NT010PU」のような色違いは、商品名の書き方が違うだけで似かたが 0.26〜0.39 に落ち、
  聞かれないまま記事が 2 本になった (2026-12-23)。下限を下げると、似かた 0.35〜0.5 の組だけで
  7,449 組ある。型番が同じ組は 3,441 記事で 9 組で、答えは同じ商品 4 組が 0.82 以上、ほかは 0.55 以下。
  鍵は K8 にだけある (環境変数 SAME_PRODUCT_DECISION_KEY_FILE か GEMINI_API_KEY)。無ければ
  今までどおり JAN と名前だけで判定する。答えは SAME_PRODUCT_DECISION_CACHE のファイルに
  覚えて二度と聞かない。1 回の pick で聞くのは ``DECISION_MAX_CALLS`` 回まで。失敗したら
  その回は聞くのをやめる (外さない側に倒す)。
"""
from __future__ import annotations

import glob
import hashlib
import json
import os
import re
import sys
import unicodedata
from typing import Callable, Iterable, Mapping

from series_siblings import _grams, normalize_name

MIN_NAME_LEN = 8

DECISION_API_URL = "https://generativelanguage.googleapis.com/v1beta/decisions"
DECISION_MODEL = "gemini-decision-1"
# 試験 (100 組) で別の商品の最高が 0.46・同じ商品 8 組のうち 7 組が 0.61 以上だった線
DECISION_THRESHOLD = 0.6
# これより似ていない組は聞かない (試験の母集団の下限。規則で捕まらない組の 9 割以上は 0.5〜0.8)
DECISION_MIN_SIMILARITY = 0.5
# 1 候補で聞く相手の数 (似ている順)
DECISION_MAX_PER_ASIN = 2
# 型番が同じで似かたが下限に届かない相手を、上とは別に聞く数
DECISION_MAX_MODEL_PER_ASIN = 2
# 型番: 英字 2〜5 + 数字 3〜6 桁。後ろの英字 3 字までは色・版の印とみて落とす。英字 1 字は寸法
# (H220) や車両の形式 (E233) に当たるので見ない
_MODEL = re.compile(r"(?<![A-Z0-9])([A-Z]{2,5})-?(\d{3,6})(?:-?[A-Z]{1,3})?(?![A-Z0-9])")
# 1 回の pick で聞く回数の上限。1 回は最長 DECISION_TIMEOUT 秒で、再試行しないので
# 最悪でも 40 x 20 秒 = 13 分強。答えはキャッシュするので 2 回目以降はほぼ聞かない
DECISION_MAX_CALLS = 40
DECISION_TIMEOUT = 20
DECISION_QUESTION = {"same_product": {
    "type": "noul",
    "instructions": ("Two Amazon Japan listings of toys (`title_a`, `title_b`). Should they be treated as the SAME "
                     "product, so that a comparison site writes only one article for them?"),
    "criteria": {
        "true_description": ("Same item: identical product, or the same model differing only in colour, pattern, "
                             "scent, or seller / listing wording."),
        "false_description": ("Different item: a different model, character, figure, design theme, number of pieces, "
                              "set contents, size, edition, refill, or a different product of the same brand / series."),
    }}}
# 記事の本文だけ (.seo.json / .quality.json などの補助ファイルは数えない)
_ARTICLE_FILE = re.compile(r"^\d{4}-\d{2}-\d{2}-(B0[0-9A-Z]{8})\.json$")


def _clean_jan(v) -> str | None:
    s = re.sub(r"\D", "", str(v or ""))
    # 8/13 桁は JAN、12 桁は輸入品の UPC (fetch_amazon.extract_jan が jan_code に入れる)
    return s if len(s) in (8, 12, 13) else None


def _name_key(title: str | None) -> str | None:
    k = normalize_name(title or "")
    return k if len(k) >= MIN_NAME_LEN else None


def model_stems(title: str | None) -> frozenset[str]:
    """商品名の中の型番 (色の印を落としたもの)。「QX-5078-LB」→ ``{"QX5078"}``。"""
    t = unicodedata.normalize("NFKC", title or "").upper()
    return frozenset(m.group(1) + m.group(2) for m in _MODEL.finditer(t))


def read_item(asin: str, per_asin_dir: str = "data/raw/per_asin") -> dict:
    """per_asin の Amazon の item (無い・壊れていれば空)。"""
    try:
        with open(os.path.join(per_asin_dir, asin, "amazon.json"), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    item = data.get("item") if isinstance(data, dict) else None
    return item if isinstance(item, dict) else {}


def keys_of(item: Mapping | None, fallback_title: str | None = None) -> tuple[str | None, str | None]:
    """``(JAN, 正規化した商品名)``。どちらも無ければ None。"""
    item = item or {}
    return _clean_jan(item.get("jan_code")), _name_key(item.get("title") or fallback_title)


def build_index(articles_dir: str = "data/articles",
                per_asin_dir: str = "data/raw/per_asin") -> dict[str, dict[str, set[str]]]:
    """既にある記事の ``{"jan": {JAN: {ASIN}}, "name": {名前: {ASIN}}, "title": {ASIN: 商品名}}``。

    ``title`` は色違いの判定 (Decision) で似ている既存記事を探すのに使う。
    """
    idx: dict[str, dict] = {"jan": {}, "name": {}, "title": {}}
    seen: set[str] = set()
    for path in sorted(glob.glob(os.path.join(articles_dir, "*.json")), reverse=True):
        m = _ARTICLE_FILE.match(os.path.basename(path))
        if not m or m.group(1) in seen:  # 書き直しで新旧 2 本あるときは新しい方だけ
            continue
        asin = m.group(1)
        seen.add(asin)
        fallback = None
        item = read_item(asin, per_asin_dir)
        if not item.get("title"):
            try:
                with open(path, encoding="utf-8") as f:
                    fallback = ((json.load(f) or {}).get("product") or {}).get("name_full")
            except (OSError, ValueError, AttributeError):
                fallback = None
        jan, name = keys_of(item, fallback)
        if jan:
            idx["jan"].setdefault(jan, set()).add(asin)
        if name:
            idx["name"].setdefault(name, set()).add(asin)
        title = item.get("title") or fallback
        if isinstance(title, str) and title.strip():
            idx["title"][asin] = title
    return idx


def _pair_key(a: str, b: str) -> str:
    """2 つの商品名の組のキー (順番によらない)。"""
    x, y = sorted((a.strip(), b.strip()))
    return hashlib.sha1((x + "\n" + y).encode("utf-8")).hexdigest()


class DecisionDecider:
    """2 つの商品名が「同じ商品として 1 本にまとめるべきか」を Gemini Decision 1 に聞く。

    ``__call__(title_a, title_b)`` は True / False、聞けなかったら None。答えの確率は
    ``cache_path`` (JSON。無ければ覚えるだけ) に組ごとに残し、同じ組は二度と聞かない。
    1 回の失敗 (通信・HTTP・形の違う応答) でこの回は聞くのをやめる。鍵は送るヘッダーにだけ使う。
    """

    def __init__(self, key: str, cache_path: str | None = None, post: Callable | None = None,
                 threshold: float = DECISION_THRESHOLD, max_calls: int = DECISION_MAX_CALLS):
        self.key = key
        self.cache_path = cache_path
        self.threshold = threshold
        self.max_calls = max_calls
        self.calls = 0
        self.same = 0
        self.disabled = False
        self._post = post
        self.cache: dict[str, float] = {}
        if cache_path:
            try:
                with open(cache_path, encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    self.cache = {k: float(v) for k, v in data.items() if isinstance(v, (int, float))}
            except (OSError, ValueError):
                self.cache = {}

    def _save(self) -> None:
        if not self.cache_path:
            return
        try:
            tmp = self.cache_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.cache, f)
            os.replace(tmp, self.cache_path)
        except OSError:
            pass

    def probability(self, title_a: str, title_b: str) -> float | None:
        k = _pair_key(title_a, title_b)
        if k in self.cache:
            return self.cache[k]
        if self.disabled or self.calls >= self.max_calls:
            return None
        self.calls += 1
        body = {"model": DECISION_MODEL, "questions": DECISION_QUESTION,
                "input": json.dumps({"title_a": title_a, "title_b": title_b}, ensure_ascii=False)}
        try:
            post = self._post
            if post is None:
                import requests
                post = requests.post
            r = post(DECISION_API_URL, json=body, headers={"x-goog-api-key": self.key},
                     timeout=DECISION_TIMEOUT)
            if r.status_code != 200:
                raise RuntimeError(f"HTTP {r.status_code}")
            p = float(r.json()["answers"]["same_product"]["noul"])
            if not 0.0 <= p <= 1.0:  # NaN もここで落ちる
                raise RuntimeError("probability out of range")
        except Exception as e:  # noqa: BLE001 — 聞けなければ外さない側に倒す
            self.disabled = True
            print(f"same product decision disabled for this run: {e.__class__.__name__}"
                  f"{': ' + str(e) if isinstance(e, RuntimeError) else ''}", file=sys.stderr)
            return None
        self.cache[k] = p
        self._save()
        return p

    def __call__(self, title_a: str, title_b: str) -> bool | None:
        p = self.probability(title_a, title_b)
        if p is None:
            return None
        if p >= self.threshold:
            self.same += 1
            return True
        return False


def decision_key_from_env(env: Mapping[str, str] | None = None) -> str:
    """Gemini Decision の鍵。無ければ ""。

    SAME_PRODUCT_DECISION_KEY_FILE: GEMINI_API_KEY=... の行を持つ env ファイル (K8 の secrets)。
    GEMINI_API_KEY: 直接の鍵 (ファイルより後)。
    """
    env = os.environ if env is None else env
    key = ""
    path = (env.get("SAME_PRODUCT_DECISION_KEY_FILE") or "").strip()
    if path:
        try:
            with open(path, encoding="utf-8") as f:
                for line in f:
                    m = re.match(r"\s*GEMINI_API_KEY\s*=\s*(.+?)\s*$", line)
                    if m:
                        key = m.group(1).strip().strip('"').strip("'")
                        break
        except OSError:
            key = ""
    return key or (env.get("GEMINI_API_KEY") or "").strip()


def decider_from_env(env: Mapping[str, str] | None = None) -> DecisionDecider | None:
    """環境変数から ``DecisionDecider`` を作る。鍵が無ければ None (今までどおりの判定)。

    鍵は ``decision_key_from_env``。SAME_PRODUCT_DECISION_CACHE: 答えを覚えるファイル。
    """
    env = os.environ if env is None else env
    key = decision_key_from_env(env)
    if not key:
        return None
    return DecisionDecider(key, (env.get("SAME_PRODUCT_DECISION_CACHE") or "").strip() or None)


def make_checker(index: Mapping[str, Mapping[str, set[str]]],
                 items: Iterable[Mapping] = (),
                 per_asin_dir: str = "data/raw/per_asin",
                 read: Callable[[str], dict] | None = None,
                 decider: Callable[[str, str], bool | None] | None = None) -> Callable[[str], str | None]:
    """ASIN -> 同じ商品の既存記事の ASIN (無ければ None) を返す関数。

    ``items`` は amazon.json の items[] (JAN と商品名を先にここから取る。無い ASIN は per_asin)。
    自分自身の記事は数えない (書き直しの候補を自分と一致させない)。

    返す関数には ``.claim(asin)`` が付いている。候補として選んだ ASIN を claim すると、
    同じ回の後の判定で、その商品の別出品も外す (まだ記事になっていない同じ商品が同じ日の
    候補に 2 件並んだとき)。

    ``decider`` (``DecisionDecider`` か同じ形の関数) を渡すと、JAN と名前で決まらない ASIN を、
    商品名の似かたが ``DECISION_MIN_SIMILARITY`` 以上の既存記事・claim 済みの候補と比べて、
    似ている順に ``DECISION_MAX_PER_ASIN`` 件まで聞く (色違い・香り違い・表記違い)。似かたが届かなくても
    型番が同じ相手は、別に ``DECISION_MAX_MODEL_PER_ASIN`` 件まで聞く。
    """
    by_asin = {i.get("asin"): i for i in items if isinstance(i, dict) and i.get("asin")}
    reader = read or (lambda a: read_item(a, per_asin_dir))
    keys_cache: dict[str, tuple[str | None, str | None]] = {}
    title_cache: dict[str, str | None] = {}
    claimed: dict[str, dict[str, str]] = {"jan": {}, "name": {}}
    # 似ている相手を探す表: ASIN -> (商品名, 3 文字の組)。既存記事は作るときに 1 回だけ計算する
    grams: dict[str, tuple[str, frozenset]] = {}
    if decider is not None:
        for a, t in (index.get("title") or {}).items():
            g = _grams(normalize_name(t))
            if g:
                grams[a] = (t, g)

    def _keys(asin: str) -> tuple[str | None, str | None]:
        if asin not in keys_cache:
            try:
                item = dict(reader(asin) or {})
                own = by_asin.get(asin) or {}
                for k in ("jan_code", "title"):  # amazon.json の今日の値を優先する
                    if own.get(k):
                        item[k] = own[k]
                keys_cache[asin] = keys_of(item)
                t = item.get("title")
                title_cache[asin] = t if isinstance(t, str) and t.strip() else None
            except Exception:  # 判定の失敗で pick を止めない (fail-open)
                keys_cache[asin] = (None, None)
                title_cache[asin] = None
        return keys_cache[asin]

    def _decide(asin: str) -> str | None:
        title = title_cache.get(asin)
        if not title or not grams:
            return None
        g = _grams(normalize_name(title))
        if not g:
            return None
        near, same_model = [], []
        stems = model_stems(title)
        for other, (t, og) in grams.items():
            if other == asin:
                continue
            s = len(g & og) / len(g | og)
            if s >= DECISION_MIN_SIMILARITY:
                near.append((s, other, t))
            elif stems and stems & model_stems(t):
                same_model.append((s, other, t))
        near.sort(key=lambda x: (-x[0], x[1]))
        same_model.sort(key=lambda x: (-x[0], x[1]))
        for _, other, t in near[:DECISION_MAX_PER_ASIN] + same_model[:DECISION_MAX_MODEL_PER_ASIN]:
            try:
                if decider(title, t):
                    return other
            except Exception:  # noqa: BLE001 — 判定の失敗で pick を止めない
                return None
        return None

    def check(asin: str) -> str | None:
        jan, name = _keys(asin)  # 読み込みは 1 ASIN 1 回 (索引の引き当ては毎回でも軽い)
        for kind, key in (("jan", jan), ("name", name)):
            if not key:
                continue
            others = sorted(set(index.get(kind, {}).get(key, ())) - {asin})
            if others:
                return others[0]
            other = claimed[kind].get(key)
            if other and other != asin:
                return other
        if decider is not None:
            return _decide(asin)
        return None

    def claim(asin: str) -> None:
        jan, name = _keys(asin)
        for kind, key in (("jan", jan), ("name", name)):
            if key:
                claimed[kind].setdefault(key, asin)
        if decider is not None and asin not in grams:  # 同じ回の後の候補 (色違い) とも比べる
            t = title_cache.get(asin)
            g = _grams(normalize_name(t)) if t else frozenset()
            if g:
                grams[asin] = (t, g)

    check.claim = claim  # type: ignore[attr-defined]
    return check
