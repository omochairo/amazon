"""ジャンルの特集 (build_category_hubs.THEMES) に足せるジャンルを数える (navi-brain#211 L2)。

特集を足すのは人 (THEMES に 1 件書いて PR)。ここは「足してよい条件を満たすジャンル」を
数えて並べるだけで、ページは作らない。通ったものを週 1 本まで足す (#211 の推奨 3)。

候補のジャンル: おもちゃの種類の語 (data/toy_types.yaml のキーワードと data/cluster_plan.yaml の
当てる語) のうち、
- その語を含む選ぶ系の検索 (おすすめ・人気・ランキング・違い・どれ・選び方・比較・何歳・〜歳) が
  需要のデータ (本家の検索・navi の検索・競合サイトの検索語) に 1 本以上ある語。競合サイトの
  検索語は空白が抜けている (「三輪車2歳」) ので、検索語から語を切り出さず、語彙の側から探す
- キャラクター名でない (キャラクターは L1 の IP ハブ。data/character_terms.yaml)
- ブランド名でない (ブランドはブランドのページ。data/brand_taxonomy.yaml に完全一致)

通る条件 (#211 12.3 L2 と推奨 3):
- その語に当たる記事が ``MIN_ARTICLES`` 本以上
- そのうち知育スコア ``MIN_IVS`` 以上が ``MIN_ELIGIBLE`` 本以上
- 上位 ``TOP_N`` 件 (特集に並ぶ商品) の ``MAX_OVERLAP`` 以上が、既存のページに入っていない。
  特集 (THEMES)・キャラクターのページ・先に通った候補とは、そのページに当たる商品全部と比べる
  (「アルファベット」は「英語」の上位 24 件とは 2 割しか重ならないが、ほぼ全部が英語の棚に入る)。
  年齢のページとは上位どうしで比べる (年齢のページは全商品を年齢で分けるので、全部と比べると
  どの候補も重なる)

当たり方は THEMES と同じ (build_category_hubs.build_theme_text_index の題・商品名・タグ・
キーワード・特徴・知育の領域への部分一致)。特集に足したときに並ぶ商品と同じ数え方にするため。

使い方:
    python scripts/genre_hub_candidates.py            # 全候補の表 (通ったもの・落ちた理由)
    python scripts/genre_hub_candidates.py --json     # 機械向け
    python scripts/genre_hub_candidates.py --pick 1   # 今週足す 1 本 (通ったものの先頭)

需要語と件数は public の Issue・PR に貼らない (狙っている語になる。CLAUDE.md)。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable

sys.path.insert(0, str(Path(__file__).resolve().parent))

import hub_order  # noqa: E402
from score_calculator import TRUSTED_MIN_IVS  # noqa: E402

MIN_ARTICLES = 15
MIN_ELIGIBLE = 8
MIN_IVS = TRUSTED_MIN_IVS
TOP_N = 24          # build_category_hubs の --top-n の既定 (特集に並ぶ件数)
MAX_OVERLAP = 0.6

# 選ぶ系の検索 (#211 の G0 で数えた語と同じ: おすすめ・人気・ランキング・違い・どれ・歳。
# 選び方・比較・オススメを足した)
SELECTION_MARKERS = ("おすすめ", "オススメ", "人気", "ランキング", "違い", "どれ", "選び方", "比較", "何歳")
_AGE_RE = re.compile(r"[0-9]+(歳|才)")
_REGEX_CHARS = re.compile(r"[\()\[\]?*+.^$]")

# 広すぎて棚にならない語 (全記事のほとんどに当たる)
GENERIC_WORDS = frozenset({"おもちゃ", "知育玩具", "玩具", "子供", "赤ちゃん"})

DEMAND_PATH = Path("data/demand_keywords.json")
UBERSUGGEST_PATH = Path("data/analytics/ubersuggest_demand.json")
GSC_QUERY_PATH = Path("data/analytics/history/gsc_by_query.jsonl")
TOY_TYPES_PATH = Path("data/toy_types.yaml")
CLUSTER_PLAN_PATH = Path("data/cluster_plan.yaml")


@dataclass
class Candidate:
    keyword: str
    selection_queries: int
    articles: int = 0
    eligible: int = 0
    overlap: float = 0.0
    overlap_with: str | None = None
    passed: bool = False
    reasons: list[str] = field(default_factory=list)
    top: list[str] = field(default_factory=list)


def _nfkc(s: Any) -> str:
    return unicodedata.normalize("NFKC", str(s or "")).lower()


def is_selection_query(q: str) -> bool:
    """選ぶ系の検索か。「2歳」「3才」のような年齢の語も選ぶ系に数える。"""
    q = _nfkc(q)
    return any(m in q for m in SELECTION_MARKERS) or bool(_AGE_RE.search(q))


def genre_vocabulary(toy_types_path: Path = TOY_TYPES_PATH,
                     cluster_plan_path: Path = CLUSTER_PLAN_PATH) -> list[str]:
    """候補にするジャンルの語: おもちゃの種類のキーワード (data/toy_types.yaml) と、
    まとめの予定表の当てる語 (data/cluster_plan.yaml の match を | で分けた語)。"""
    import yaml

    words: list[str] = []
    try:
        tt = yaml.safe_load(toy_types_path.read_text(encoding="utf-8")) or {}
        for t in tt.get("types") or []:
            words += [str(k) for k in (t.get("keywords") or [])]
    except (OSError, yaml.YAMLError):
        pass
    try:
        cp = yaml.safe_load(cluster_plan_path.read_text(encoding="utf-8")) or {}
        for c in cp.get("clusters") or []:
            words += [w for w in str(c.get("match") or "").split("|") if w and not _REGEX_CHARS.search(w)]
    except (OSError, yaml.YAMLError):
        pass
    out: list[str] = []
    for w in words:
        k = _nfkc(w).strip()
        if len(k) >= 2 and k not in out and k not in GENERIC_WORDS:
            out.append(k)
    return out


def demand_queries(demand_path: Path = DEMAND_PATH, ubersuggest_path: Path = UBERSUGGEST_PATH,
                   gsc_query_path: Path = GSC_QUERY_PATH) -> set[str]:
    """需要の検索語 (重複なし・NFKC 小文字・空白なし)。本家と navi の検索・競合サイトの検索語。"""
    qs: list[str] = []

    def _json(path: Path) -> Any:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}

    for e in (_json(demand_path).get("keywords") or []):
        if isinstance(e, dict):
            qs.append(str(e.get("keyword") or ""))
            qs += [str(x) for x in (e.get("source_queries") or [])]
    for e in (_json(ubersuggest_path).get("keywords") or []):
        if isinstance(e, dict):
            qs.append(str(e.get("query") or ""))
    try:
        with gsc_query_path.open(encoding="utf-8") as f:
            for line in f:
                try:
                    qs.append(str(json.loads(line).get("query") or ""))
                except (json.JSONDecodeError, AttributeError):
                    continue
    except OSError:
        pass
    return {re.sub(r"\s+", "", _nfkc(q)) for q in qs if q}


def demand_terms(vocab: Iterable[str], queries: Iterable[str], *, is_character, is_brand) -> list[tuple[str, int]]:
    """``[(ジャンルの語, その語を含む選ぶ系の検索の数)]``。0 本の語・キャラクター名・ブランド名は外す。"""
    sel = [q for q in queries if is_selection_query(q)]
    out: list[tuple[str, int]] = []
    for w in vocab:
        if is_character(w) or is_brand(w):
            continue
        key = re.sub(r"\s+", "", _nfkc(w))
        n = sum(1 for q in sel if key in q)
        if n:
            out.append((w, n))
    return sorted(out, key=lambda t: (-t[1], t[0]))


def overlap_ratio(top: list[str], other: set[str]) -> float:
    if not top:
        return 0.0
    return sum(1 for a in top if a in other) / len(top)


def evaluate(
    terms: list[tuple[str, int]],
    records,
    text_index: dict[str, str],
    existing: dict[str, set[str]],
    *,
    min_articles: int = MIN_ARTICLES,
    min_eligible: int = MIN_ELIGIBLE,
    min_ivs: float = MIN_IVS,
    top_n: int = TOP_N,
    max_overlap: float = MAX_OVERLAP,
) -> list[Candidate]:
    """候補を数える。``existing`` は既存のページ ``{名前: 比べる ASIN の集合}`` (existing_hubs)。

    重なりは候補の上位のうち既存のページの集合に入っている割合。通った候補の当たる商品
    (スコアの条件を満たすもの全部) は、後に並ぶ候補の比べる相手に足す (「お絵かき」と
    「クレヨン」のように同じ棚を指す語を 2 本作らない)。
    並びは選ぶ系の検索が多い順 (``terms`` の順)。
    """
    by_asin = {r.asin: r for r in records}
    compare = dict(existing)
    out: list[Candidate] = []
    for kw, nq in terms:
        c = Candidate(keyword=kw, selection_queries=nq)
        hits = [by_asin[a] for a, t in text_index.items() if kw in t and a in by_asin]
        c.articles = len(hits)
        good = [r for r in hits if r.ivs_score is not None and r.ivs_score >= min_ivs]
        c.eligible = len(good)
        good.sort(key=lambda r: (hub_order.rank_key(r), r.asin))
        c.top = [r.asin for r in good[:top_n]]
        if c.articles < min_articles:
            c.reasons.append(f"articles<{min_articles}")
        if c.eligible < min_eligible:
            c.reasons.append(f"ivs{min_ivs}+<{min_eligible}")
        for name, asins in compare.items():
            r = round(overlap_ratio(c.top, asins), 3)
            if r > c.overlap:
                c.overlap, c.overlap_with = r, name
        if c.top and c.overlap >= max_overlap:
            c.reasons.append(f"overlap>={max_overlap:.0%}:{c.overlap_with}")
        c.passed = not c.reasons
        if c.passed:
            compare[f"candidate:{kw}"] = {r.asin for r in good}
        out.append(c)
    return out


def existing_hubs(records, text_index: dict[str, str], articles_dir: Path, *, top_n: int = TOP_N,
                  min_ivs: float = MIN_IVS) -> dict[str, set[str]]:
    """比べる相手: 特集 (THEMES)・キャラクターのページは当たる商品全部、年齢のページは上位 ``top_n``。"""
    import build_category_hubs as bch
    import ip_hubs as iph
    from candidate_priority import load_character_terms

    out: dict[str, set[str]] = {}
    for key, theme in bch.THEMES.items():
        pool = bch.build_hub(records, text_index, theme, top_n=len(records),
                             min_ivs=theme.get("min_ivs", min_ivs))
        out[f"theme:{key}"] = {r.asin for r in pool}
    mm_index = bch.build_min_months_index(articles_dir)
    brand_index = bch.build_brand_index(articles_dir)
    for key, hub in bch.AGE_HUBS.items():
        # 本番と同じ同一メーカーの上限 (build_category_hubs の --age-max-per-brand の既定)
        top = bch.build_age_hub(records, mm_index, hub, top_n=top_n, min_ivs=min_ivs,
                                brand_index=brand_index, max_per_brand=bch.AGE_MAX_PER_BRAND)
        out[f"age:{key}"] = {r.asin for r in top}
    raw_index = iph.load_raw_articles(articles_dir)
    terms = load_character_terms()
    for key, hub in iph.IP_HUBS.items():
        aliases = (hub["character"], *terms.get(hub["character"], ()))
        pool = iph.select_ip_records(records, raw_index, aliases, hub.get("exclude") or ())
        out[f"ip:{key}"] = {r.asin for r in pool}
    return out


def _is_character_fn():
    from candidate_priority import load_character_terms, match_character
    terms = load_character_terms()
    return lambda kw: match_character({"title": kw}, terms) is not None


def _is_brand(kw: str) -> bool:
    from brand_normalizer import normalize
    return normalize(kw).match_type == "exact"


def run(articles_dir: Path = Path("data/articles"), demand_path: Path = DEMAND_PATH) -> list[Candidate]:
    import build_category_hubs as bch
    from build_feature_lists import _dedupe_by_asin, load_articles

    terms = demand_terms(genre_vocabulary(), demand_queries(demand_path),
                         is_character=_is_character_fn(), is_brand=_is_brand)
    records = _dedupe_by_asin(load_articles(articles_dir))
    hub_order.annotate(records, articles_dir)
    text_index = bch.build_theme_text_index(articles_dir)
    return evaluate(terms, records, text_index, existing_hubs(records, text_index, articles_dir))


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--articles-dir", type=Path, default=Path("data/articles"))
    p.add_argument("--demand", type=Path, default=DEMAND_PATH)
    p.add_argument("--json", action="store_true", help="JSON で出す")
    p.add_argument("--pick", type=int, default=0, help="通ったものの先頭 N 本だけ出す")
    p.add_argument("--all", action="store_true", help="記事が 1 本も当たらない語も表に出す")
    a = p.parse_args(argv)
    cands = run(a.articles_dir, a.demand)
    if a.pick:
        cands = [c for c in cands if c.passed][:a.pick]
    elif not a.all:
        cands = [c for c in cands if c.articles > 0]
    if a.json:
        print(json.dumps([asdict(c) for c in cands], ensure_ascii=False, indent=2))
        return 0
    print(f"{'pass':4} {'keyword':20} {'sel':>4} {'art':>4} {'ivs':>4} {'ovl':>5}  reasons")
    for c in cands:
        print(f"{'OK' if c.passed else '--':4} {c.keyword[:20]:20} {c.selection_queries:>4} {c.articles:>4} "
              f"{c.eligible:>4} {c.overlap:>5.0%}  {' '.join(c.reasons)}")
    print(f"passed: {sum(c.passed for c in cands)} / {len(cands)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
