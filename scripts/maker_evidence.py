"""作り手をどこまで確かめられたか (navi-brain#293 案3)。

``data/brand_taxonomy.yaml`` に載っていない作り手は、これまで一律で「無名」として低い点になっていた。
表に手で足し続けなくても済むように、次の裏付けのどれかがあれば表に載っている会社と同じに扱う。

  3 = 裏付けあり     表 (S〜C) にある会社 / 事業者番号 (JAN の先頭) が表の会社と同じ / この品が受賞している
                     / トイザらスで扱っている / 受賞・玩具団体・量販店のどれかを確かめた会社
  2 = 会社だけ分かる 運営会社は分かるが、上の裏付けが見つかっていない
  1 = 確かめられない

材料は ``data/maker_evidence.json`` 1 つにまとめる。

  jan_prefixes  表の会社の JAN から自動で作る (``refresh``)
  store_listed  トイザらスで見つかった ASIN (``data/raw/store_offers.json`` から自動で足す)
  makers        ブランド名 → 会社名と段階。人か AI が調べて確かめたもの
  awards        ASIN → 賞の名前。別の品・シリーズ・会社の賞の話は入れない

**自動の更新は足すだけで、消さない。** 店の在庫が切れただけで点が下がらないようにするため。

  python scripts/maker_evidence.py refresh   # JAN とトイザらスの分を足す
"""
from __future__ import annotations

import argparse
import collections
import functools
import json
import pathlib
import re
import sys
from typing import Any

from brand_normalizer import NormalizedBrand, normalize

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
REL_PATH = pathlib.Path("data") / "maker_evidence.json"
VERIFIED, COMPANY_ONLY, UNKNOWN = 3, 2, 1

# 賞の名前。商品名か Amazon の説明にあるときだけ数える (記事の本文は書き手の AI の文なので使わない)
_AWARD = re.compile(r"(日本おもちゃ大賞|グッド・?トイ|グッドデザイン賞|キッズデザイン賞|ドイツ年間ゲーム大賞|ウッドデザイン賞)"
                    r"[^。、\n]{0,24}?(受賞|選定|大賞|優秀賞|に選ばれ|認定)")
# 「シリーズが受賞」「受賞メーカー」のように、この品の賞ではない書き方
_AWARD_OTHER = re.compile(r"(シリーズ|メーカー|ブランド|会社|当社|弊社|他の|歴代)")


def _norm(s: Any) -> str:
    return re.sub(r"[\s・()（）_.\-]", "", str(s or "").lower())


def jan_prefix(jan: Any) -> str | None:
    """JAN の事業者番号。456〜459 で始まるものは 9 桁、ほかは 7 桁。"""
    j = str(jan or "")
    if len(j) != 13 or not j.isdigit():
        return None
    return j[:9] if j[:3] in ("456", "457", "458", "459") else j[:7]


def check(data: Any) -> list[str]:
    """台帳の形の間違い。無ければ空。"""
    if not isinstance(data, dict):
        return ["いちばん外が辞書でない"]
    bad = [f"{k} が辞書でない" for k in ("jan_prefixes", "makers", "awards") if not isinstance(data.get(k) or {}, dict)]
    if not isinstance(data.get("store_listed") or [], list):
        bad.append("store_listed が並びでない")
    if not bad:
        bad = [f"makers の {k} の level が 1〜3 でない" for k, v in (data.get("makers") or {}).items()
               if not isinstance(v, dict) or v.get("level") not in (1, 2, 3)]
    return bad


@functools.lru_cache(maxsize=4)
def _load(path: str) -> dict[str, Any]:
    """台帳が無いのは空と同じ (テスト・別のリポジトリ)。あるのに形が崩れているときは止める。
    黙って空にすると、何百品もの点が一度に「会社を確かめられない」へ落ちる。"""
    try:
        data = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        data = {}
    except (OSError, json.JSONDecodeError) as e:
        raise RuntimeError(f"{path} を読めない: {e}") from e
    problems = check(data)
    if problems:
        raise RuntimeError(f"{path} の形が違う: {'; '.join(problems[:3])}")
    out = {k: data.get(k) or {} for k in ("jan_prefixes", "makers", "awards")}
    out["store_listed"] = frozenset(data.get("store_listed") or ())
    names: dict[str, str] = {}
    for k in out["makers"]:
        if len(_norm(k)) >= 4:
            names[_norm(k)] = k
    out["maker_names"] = names
    return out


def load(repo_root: pathlib.Path | None = None) -> dict[str, Any]:
    return _load(str((repo_root or REPO_ROOT) / REL_PATH))


def _maker_entry(ev: dict[str, Any], *names: str) -> dict[str, Any] | None:
    """出品名の表記ゆれ (「SHOP SHIMATARO」など) は、調べた名前がそのまま入っていれば同じ会社とみなす。"""
    for s in names:
        if (s or "").strip() in ev["makers"]:
            return ev["makers"][s.strip()]
        hit = [k for n, k in ev["maker_names"].items() if n in _norm(s)]
        if len(hit) == 1:
            return ev["makers"][hit[0]]
    return None


def award_in_text(title: str, features: list[Any]) -> str:
    """商品名か Amazon の説明に、この品の賞と読める書き方があれば賞の名前を返す。"""
    for s in [title, *map(str, features)]:
        m = _AWARD.search(s or "")
        if m and not _AWARD_OTHER.search(s[max(0, m.start() - 12):m.end() + 12]):
            return m.group(1)
    return ""


def level_of(asin: str, brand: NormalizedBrand, raw_brand: str, jan: Any,
             repo_root: pathlib.Path | None = None) -> int:
    if brand.tier in ("S", "A", "B", "C"):
        return VERIFIED
    ev = load(repo_root)
    if jan_prefix(jan) in ev["jan_prefixes"] or asin in ev["awards"] or asin in ev["store_listed"]:
        return VERIFIED
    entry = _maker_entry(ev, raw_brand, brand.canonical)
    return int(entry["level"]) if entry else UNKNOWN


def award_of(asin: str, level: int, title: str, features: list[Any],
             repo_root: pathlib.Path | None = None) -> str:
    """この品の賞の名前。説明文から読むのは、作り手をほかの方法で確かめられた品だけ
    (売り手が書いた「受賞」だけで、確かめられない品の点が上がらないようにする)。"""
    known = load(repo_root)["awards"].get(asin)
    if known:
        return str(known)
    return award_in_text(title, features) if level == VERIFIED else ""


# ---------------------------------------------------------------- 自動の更新 (足すだけ)

def _json(path: pathlib.Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def collect_prefixes(repo_root: pathlib.Path) -> dict[str, str]:
    """表の会社の JAN から、2 品以上・8 割以上が同じ会社の事業者番号だけを取り出す。"""
    seen: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for f in (repo_root / "data" / "articles").glob("*.json"):
        d = _json(f)
        p = d.get("product") if isinstance(d, dict) else None
        if not isinstance(p, dict) or not p.get("asin"):
            continue
        b = normalize(p.get("brand"))
        if b.tier not in ("S", "A", "B", "C"):
            continue
        item = (_json(repo_root / "data" / "raw" / "per_asin" / p["asin"] / "amazon.json") or {}).get("item") or {}
        pre = jan_prefix(item.get("jan_code"))
        if pre:
            seen[pre][b.canonical] += 1
    out = {}
    for pre, c in seen.items():
        name, n = c.most_common(1)[0]
        if sum(c.values()) >= 2 and n / sum(c.values()) >= 0.8:
            out[pre] = name
    return out


def collect_store_listed(repo_root: pathlib.Path) -> set[str]:
    d = _json(repo_root / "data" / "raw" / "store_offers.json") or {}
    items = d.get("items", d)
    return {a for a, v in items.items() if isinstance(v, dict)
            and any(isinstance(x, dict) and x.get("status") == "found" for x in v.values())}


def refresh(repo_root: pathlib.Path | None = None) -> dict[str, int]:
    root = repo_root or REPO_ROOT
    path = root / REL_PATH
    data = _json(path)
    if not isinstance(data, dict):
        raise RuntimeError(f"{REL_PATH} を読めないので更新しない")
    pre = {**collect_prefixes(root), **(data.get("jan_prefixes") or {})}
    store = sorted(collect_store_listed(root) | set(data.get("store_listed") or ()))
    added = {"jan_prefixes": len(pre) - len(data.get("jan_prefixes") or {}),
             "store_listed": len(store) - len(data.get("store_listed") or ())}
    data["jan_prefixes"], data["store_listed"] = pre, store
    write(data, path)
    return added


def write(data: dict[str, Any], path: pathlib.Path) -> None:
    path.write_bytes((json.dumps(data, ensure_ascii=False, sort_keys=True, indent=1) + "\n").encode("utf-8"))
    _load.cache_clear()


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cmd", choices=("refresh",))
    ap.parse_args(argv)
    print("maker_evidence:", refresh())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
