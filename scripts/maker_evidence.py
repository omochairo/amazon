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
  awards        ASIN → 賞の名前。賞のデータベース (awards.py) に入れていない賞だけ。人か AI が読んで確かめたもの
  records       会社 → 外の記録の種類 (member = 日本玩具協会の会員 / store = トイザらスでの扱い /
                goodtoy = グッド・トイの公式受賞が 3 回以上)

この品の受賞は ``data/award_marks.json`` (award_match.py が賞のデータベースと突き合わせたもの) を見る。
売り手が書いた「受賞」だけでは数えない。

**jan_prefixes と store_listed の自動の更新は足すだけで、消さない。** 店の在庫が切れただけで点が
下がらないようにするため。records は、公式の写しと記事から毎回作り直す。

**実績の厚い会社** (``is_proven``) は、裏付けがあり、表の S・A の会社か、外の記録が 2 種類以上ある会社。
この品の受賞は会社の確かさには数えない (K 2026-12-28。数えていたころは、受賞した 1 品だけの会社が 5、
レゴ 192 品とボーネルンド 56 品が全部 4 だった)。

  python scripts/maker_evidence.py refresh   # 自動で作る分を更新する
"""
from __future__ import annotations

import argparse
import collections
import functools
import html
import json
import pathlib
import re
import sys
import unicodedata
from typing import Any

import awards
import official_lists
from brand_normalizer import NormalizedBrand, normalize

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
REL_PATH = pathlib.Path("data") / "maker_evidence.json"
VERIFIED, COMPANY_ONLY, UNKNOWN = 3, 2, 1
PROVEN_TIERS = ("S", "A")
PROVEN_RECORDS = 2         # 外の記録がこの数だけあれば、表の S・A と同じに扱う
GOODTOY_WINS = 3           # 会社の実績と数える受賞の回数
KEEP_RATE = 0.7            # 作り直して前のこの割合より減ったら、前の分を残す


def _norm(s: Any) -> str:
    return re.sub(r"[\s・()（）_.\-]", "", str(s or "").lower())


def jan_prefix(jan: Any) -> str | None:
    """JAN の事業者番号。456〜459 で始まるものは 9 桁、ほかは 7 桁。"""
    j = str(jan or "")
    if len(j) != 13 or not j.isdigit():
        return None
    return j[:9] if j[:3] in ("456", "457", "458", "459") else j[:7]


_DICTS = ("jan_prefixes", "makers", "awards", "records")


def check(data: Any) -> list[str]:
    """台帳の形の間違い。無ければ空。"""
    if not isinstance(data, dict):
        return ["いちばん外が辞書でない"]
    bad = [f"{k} が辞書でない" for k in _DICTS if not isinstance(data.get(k) or {}, dict)]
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
    return _ready(data)


def _ready(data: dict[str, Any]) -> dict[str, Any]:
    """読んだ中身を、照合に使う形にする。"""
    out = {k: data.get(k) or {} for k in _DICTS}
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


def level_of(asin: str, brand: NormalizedBrand, raw_brand: str, jan: Any,
             repo_root: pathlib.Path | None = None) -> int:
    if brand.tier in ("S", "A", "B", "C"):
        return VERIFIED
    ev = load(repo_root)
    if jan_prefix(jan) in ev["jan_prefixes"] or asin in ev["store_listed"] or awards_of(asin, repo_root):
        return VERIFIED
    entry = _maker_entry(ev, raw_brand, brand.canonical)
    return int(entry["level"]) if entry else UNKNOWN


def awards_of(asin: str, repo_root: pathlib.Path | None = None) -> list[str]:
    """この品の受賞 (「日本おもちゃ大賞2024 大賞」など)。点には入れず、印として見せる。"""
    other = load(repo_root)["awards"].get(asin)
    return [awards.label(m) for m in awards.marks_of(asin, repo_root)] + ([str(other)] if other else [])


# ---------------------------------------------------------------- 会社の実績

_LEGAL = re.compile(r"株式会社|有限会社|合同会社|\([^()]*\)")      # かっこ = (株) や「（amanoppo）」のような書きそえ


def company_key(name: Any) -> str:
    """会社の名前をそろえる。表にある会社は表の名前、無い会社は「株式会社」とかっこ書きを外した名前。"""
    b = normalize(str(name or ""))
    return b.canonical if b.tier in ("S", "A", "B", "C") else key_of(_LEGAL.sub("", nfkc(name)))


def company_of(brand: NormalizedBrand, raw_brand: str, jan: Any, ev: dict[str, Any]) -> str:
    """この品を出している会社。分からなければ空。"""
    if brand.tier in ("S", "A", "B", "C"):
        return brand.canonical
    owner = ev["jan_prefixes"].get(jan_prefix(jan) or "")
    if owner:
        return company_key(owner)
    entry = _maker_entry(ev, raw_brand, brand.canonical)
    return company_key(entry.get("company")) if entry else ""


def is_proven(level: int, brand: NormalizedBrand, raw_brand: str, jan: Any,
              repo_root: pathlib.Path | None = None) -> bool:
    """実績の厚い会社か。表の S・A の会社か、外の記録が 2 種類以上ある会社。"""
    if level != VERIFIED:
        return False
    ev = load(repo_root)
    company = company_of(brand, raw_brand, jan, ev)
    if not company:
        return False
    return (brand.tier in PROVEN_TIERS or normalize(company).tier in PROVEN_TIERS
            or len(ev["records"].get(company) or ()) >= PROVEN_RECORDS)


# ---------------------------------------------------------------- 自動の更新

def _json(path: pathlib.Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def nfkc(s: Any) -> str:
    return unicodedata.normalize("NFKC", html.unescape(str(s or "")))


def key_of(s: Any) -> str:
    return re.sub(r"[\W_]+", "", nfkc(s).lower())


def products(repo_root: pathlib.Path) -> list[dict[str, Any]]:
    """記事のある品の、名前・ブランド・JAN。"""
    out = []
    for f in sorted((repo_root / "data" / "articles").glob("*.json")):
        d = _json(f)
        p = d.get("product") if isinstance(d, dict) else None
        if not isinstance(p, dict) or not p.get("asin"):
            continue
        item = (_json(repo_root / "data" / "raw" / "per_asin" / p["asin"] / "amazon.json") or {}).get("item") or {}
        raw = str(p.get("brand") or "")
        out.append({"asin": p["asin"], "name": str(p.get("name") or ""), "raw": raw, "brand": normalize(raw),
                    "title": str(item.get("title") or ""), "jan": item.get("jan_code"),
                    "features": [str(f) for f in item.get("features") or []] if isinstance(item.get("features"), list) else []})
    return out


def collect_prefixes(items: list[dict[str, Any]]) -> dict[str, str]:
    """表の会社の JAN から、2 品以上・8 割以上が同じ会社の事業者番号だけを取り出す。"""
    seen: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for x in items:
        pre = jan_prefix(x["jan"])
        if pre and x["brand"].tier in ("S", "A", "B", "C"):
            seen[pre][x["brand"].canonical] += 1
    out = {}
    for pre, c in seen.items():
        name, n = c.most_common(1)[0]
        if sum(c.values()) >= 2 and n / sum(c.values()) >= 0.8:
            out[pre] = name
    return out


def makers_in(s: str) -> list[str]:
    """公式の一覧の会社の欄「ダントーイ社（デンマーク）／株式会社ボーネルンド（東京都）」を会社ごとに分ける。"""
    s = _LEGAL.sub("", re.sub(r"\((?!株|有|同)[^)]*\)", "/", nfkc(s)))
    names = (re.sub(r"社$", "", x.strip()) for x in re.split(r"[/、]", s))
    return [n for n in names if len(key_of(n)) >= 2]


def core_of(name: str, words: list[str]) -> str:
    """商品名から会社・ブランドの名前を外した残り。"""
    out = key_of(name)
    for w in words:
        out = out.replace(w, "")
    return out


def _same_company(items: list[dict[str, Any]], ev: dict[str, Any]) -> dict[str, str]:
    """2 つの名前で載っている同じ会社 (ローヤル → トイローヤル、ThinkFun → ラベンスバーガー)。

    JAN のある品の 3 分の 2 以上が、表のほかの会社の事業者番号なら、その会社とみなす。1 品だけの会社は、
    番号の付けまちがいや販売元の番号かもしれないので、名前も重なるときだけ。"""
    seen: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for x in items:
        pre, c = jan_prefix(x["jan"]), company_of(x["brand"], x["raw"], x["jan"], ev)
        if pre and c:
            seen[c][ev["jan_prefixes"].get(pre) or c] += 1
    out = {}
    for c, n in seen.items():
        owner, k = n.most_common(1)[0]
        if owner != c and k * 3 >= sum(n.values()) * 2 and (k >= 2 or key_of(c) in key_of(owner) or key_of(owner) in key_of(c)):
            out[c] = owner
    return out


def collect_records(lists: dict[str, Any], items: list[dict[str, Any]], ev: dict[str, Any]) -> dict[str, list[str]]:
    """会社 → 外の記録の種類。記事に出てくる会社だけを残す。"""
    got: dict[str, set[str]] = collections.defaultdict(set)
    ours = {c for x in items if (c := company_of(x["brand"], x["raw"], x["jan"], ev))}
    for x in items:
        if x["asin"] in ev["store_listed"]:
            got[company_of(x["brand"], x["raw"], x["jan"], ev)].add("store")
    for m in lists["members"]:
        got[company_key(m)].add("member")
    wins = collections.Counter(k for _, _, _, maker, _ in lists["goodtoy"] for k in {company_key(m) for m in makers_in(maker)})
    for c, n in wins.items():
        if n >= GOODTOY_WINS:
            got[c].add("goodtoy")
    alone = {c: set(v) for c, v in got.items()}      # つないだ先の先までは、たどらない
    for c, owner in _same_company(items, ev).items():
        both = alone.get(c, set()) | alone.get(owner, set())
        got[c] |= both
        got[owner] |= both
    return {c: sorted(got[c]) for c in sorted(ours) if got[c]}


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
    items = products(root)
    lists = {"members": official_lists.load(root)["members"], "goodtoy": awards.load("goodtoy", root)["rows"]}
    old = {k: len(data.get(k) or ()) for k in ("jan_prefixes", "store_listed", "records")}
    data["jan_prefixes"] = {**collect_prefixes(items), **(data.get("jan_prefixes") or {})}
    data["store_listed"] = sorted(collect_store_listed(root) | set(data.get("store_listed") or ()))
    if lists["members"] and lists["goodtoy"]:      # 公式の写しが無いときは、前のまま残す
        fresh = collect_records(lists, items, _ready(data))
        if len(fresh) >= KEEP_RATE * old["records"]:      # 急に減ったのは、写しか記事が欠けた日
            data["records"] = fresh
        else:
            print(f"maker_evidence: records が {old['records']} → {len(fresh)} に減ったので、前のまま残す", file=sys.stderr)
    write(data, path)
    return {k: len(data.get(k) or ()) - n for k, n in old.items()}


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
