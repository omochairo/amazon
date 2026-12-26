"""知育スコア (50〜100 点) と 4 つの軸 (1〜5) を、確かめられた事実の数だけから計算する (navi-brain#293 案3)。

1 つの事実は 1 つの軸にだけ入り、どの事実も 1 段 = 4 点。重みは無い。

  作り手の確かさ  確かめられない 1 / 会社だけ分かる 2 / 裏付けあり 4 / さらにこの品が受賞 5
  学べる          学べる分野の数 0〜3 → 2〜5
  遊びの幅        3 から。別々の遊び方があれば +1、やるたびに変われば +1
  長く遊べる      飾る・使い切りが中心 1 / くり返し遊べる 3 / 難しさや年齢の段階あり 5

総合点は「作り手の裏付け」で範囲が決まり、範囲の中は段の数で決まる。範囲どうしは重ならない。

  裏付けあり 68〜100 / 会社だけ分かる 59〜67 / 確かめられない 50〜58。部品・付属品は 1 つ下の範囲

裏付けの無い品と部品は、ほかの 3 軸も 3 が上限。根拠が売り手の説明だけなので、良い点は
確かめられるまで数えない。

**こう決めた理由 (要素を足す・抜く前に読むこと)**

- 前の計算は、ブランドの格付け 1 つが 4 か所 (格付け・安全性・知育・長く遊べる) に効いていて、
  1 か所を直すと別の所が崩れた。いまは事実を 1 つ直すと 1 つの軸だけが 4 点動く
- 範囲を分けているのは、会社を確かめられない安い品が、高いメーカー品より上に出ないようにするため
  (2026-05-15 に「安全性」の点を入れた理由と同じ。3,357 品の総当たりで 0%)
- 値段・動画やニュースの数・取扱店の数は入れない。値段は毎日動き、動画の数は品の良さではない
- 点の内訳 (``explain``) は計算そのものなので、読者への説明と点が食い違わない

材料: 作り手の裏付け = maker_evidence.py / 遊びの中身 = play_facts.py (K8 の AI が「はい・いいえ」で
読み取って保存したもの) / 学べる分野 = 記事の ``product.edu_domains``。
"""
from __future__ import annotations

import json
import pathlib
import re
from dataclasses import dataclass, field
from typing import Any, Optional

import maker_evidence
import play_facts
from brand_normalizer import NormalizedBrand

STEP_POINTS = 4
MAX_STEPS = 8          # 学べる 3 + 遊びの幅 2 + 長く遊べる 2 + 受賞 1
GATED_STEPS = 2        # 裏付けの無い品・部品で届く段の数 (学べる 1 + 長く遊べる 1)
FLOOR = 50
# 範囲の上端。添字は「作り手の段階」、部品はその 1 つ下。いちばん下の部品だけは 50 点で固定
_TOP = {3: 100, 2: 67, 1: 58, 0: FLOOR}

# 裏付けのある本体は必ずこの点以上、それ以外は必ずこの点未満になる。
# 特集・まとめに載せてよい品かは、この線で決める (前の計算の「80 点以上」にあたる)
TRUSTED_MIN = _TOP[3] - STEP_POINTS * MAX_STEPS      # 68
TRUSTED_MIN_IVS = TRUSTED_MIN / 20.0                  # 3.4 (5 点満点の表し方)
# 会社を確かめられない品の範囲の上端。ここ以下の品には強い推奨を書かない
UNVERIFIED_MAX = _TOP[1]                              # 58

# 軸の名前はここだけに書く (キー, アイコン, 名前)
AXES = (("maker", "🛡️", "作り手の確かさ"), ("learn", "📚", "学べる"),
        ("variety", "🎨", "遊びの幅"), ("longevity", "🕰️", "長く遊べる"))

EDU_LABELS = {"STEM": "組み立て・数", "言語": "ことば", "想像": "想像", "運動": "手と体"}

# breakdown の要素。どれも整数
BREAKDOWN_KEYS = ("maker_level", "award", "edu", "split", "vary", "step", "end", "part")


@dataclass
class ScoreResult:
    total_100: int
    ivs_score: float
    breakdown: dict[str, int] = field(default_factory=dict)
    # 表示にだけ使う言葉 (点には影響しない): edu = 学べる分野の名前 / award = 賞の名前 /
    # unit = 部品の種類 / kind = 種類 (toy・game・puzzle・figure)
    labels: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------- 計算 (breakdown だけから決まる)

def is_trusted(bd: dict[str, int]) -> bool:
    """作り手の裏付けがあり、それ 1 つで遊べる品か。"""
    return bd["maker_level"] == maker_evidence.VERIFIED and not bd["part"]


def compute_ivs_axes(breakdown: dict[str, int]) -> dict[str, int]:
    """ページ・カード・比較・診断に出す 4 軸 (1〜5)。"""
    b = breakdown
    level = b["maker_level"]
    maker = 5 if b["award"] and level == 3 else {3: 4, 2: 2}.get(level, 1)
    axes = {"maker": maker,
            "learn": 2 + min(3, b["edu"]),
            "variety": 3 + b["split"] + b["vary"],
            "longevity": 3 + 2 * b["step"] - 2 * b["end"]}
    if not is_trusted(b):
        axes = {k: v if k == "maker" else min(3, v) for k, v in axes.items()}
    return axes


def steps(breakdown: dict[str, int]) -> int:
    """軸の段を足した数 (0〜8)。総合点はここからしか作らない。"""
    a = compute_ivs_axes(breakdown)
    return (a["learn"] - 2) + (a["variety"] - 3) + (a["longevity"] - 1) // 2 + (a["maker"] == 5)


def score_range(breakdown: dict[str, int]) -> tuple[int, int]:
    """この品の点の範囲 (下端, 上端)。"""
    top = _TOP[max(0, breakdown["maker_level"] - (1 if breakdown["part"] else 0))]
    limit = MAX_STEPS if is_trusted(breakdown) else GATED_STEPS
    return max(FLOOR, top - STEP_POINTS * limit), top


def total(breakdown: dict[str, int]) -> int:
    low, top = score_range(breakdown)
    limit = MAX_STEPS if is_trusted(breakdown) else GATED_STEPS
    # 賞を受けた部品でも、範囲の上には出ない
    return max(low, top - STEP_POINTS * (limit - min(limit, steps(breakdown))))


# ---------------------------------------------------------------- 材料を集める

def _amazon_item(asin: str, repo_root: pathlib.Path) -> dict[str, Any]:
    try:
        d = json.loads((repo_root / "data" / "raw" / "per_asin" / asin / "amazon.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    item = d.get("item") if isinstance(d, dict) else None
    return item if isinstance(item, dict) else {}


def calculate(
    article: dict,
    brand: NormalizedBrand,
    asin: Optional[str] = None,
    repo_root: Optional[pathlib.Path] = None,
) -> ScoreResult:
    product = article.get("product") or {}
    asin = asin or product.get("asin") or ""
    root = repo_root or pathlib.Path(__file__).resolve().parent.parent
    item = _amazon_item(asin, root) if asin else {}
    features = item.get("features") if isinstance(item.get("features"), list) else []
    facts = play_facts.load(asin, root)
    if facts is None:       # まだ読んでいない記事。名前から分かる分だけを使い、残りは「記載なし」
        name = str(product.get("name") or "")
        facts = {"unit": play_facts.unit_of(name, features), "single_use": play_facts.is_single_use(name),
                 "play": {}}
    play = facts["play"]
    unit = str(facts.get("unit") or play_facts.BODY)
    level = maker_evidence.level_of(asin, brand, str(product.get("brand") or ""), item.get("jan_code"), root)
    award = maker_evidence.award_of(asin, level, str(item.get("title") or ""), features, root)
    edu_raw = product.get("edu_domains")
    edu = [d for d in dict.fromkeys(edu_raw if isinstance(edu_raw, list) else []) if d in EDU_LABELS]
    bd = {"maker_level": level, "award": int(bool(award)), "edu": len(edu),
          "split": int(bool(play.get("split"))), "vary": int(bool(play.get("vary"))),
          "step": int(bool(play.get("step"))),
          "end": int(bool(play.get("end")) or bool(facts.get("single_use"))),
          "part": int(unit != play_facts.BODY)}
    t = total(bd)
    return ScoreResult(total_100=t, ivs_score=round(t / 20.0, 2), breakdown=bd,
                       labels={"edu": [EDU_LABELS[d] for d in edu], "award": award, "unit": unit,
                               "kind": str(facts.get("kind") or "toy")})


# ---------------------------------------------------------------- 読者への説明 (AI に書かせない)

_UNIT_PHRASE = {"部品": "部品", "付属品": "付属品", "消耗品": "使い切る補充品", "専用ソフト": "専用ソフト"}


def _cap_reason(bd: dict[str, int], labels: dict[str, Any]) -> str:
    """点の上限を低くしている理由。上限が無い品では空。"""
    if bd["part"]:
        what = _UNIT_PHRASE.get(str(labels.get("unit")), "本体が別に要る品")
        return f"{what}なので、点の上限を低くしています（これだけでは遊べません）"
    if bd["maker_level"] == maker_evidence.COMPANY_ONLY:
        return "作り手の会社は分かりますが、受賞や実店舗での扱いなどの裏付けを確認できていません"
    if bd["maker_level"] == maker_evidence.UNKNOWN:
        return "作り手の会社を確かめられないため、点の上限を低くしています"
    return ""


def _base_word(bd: dict[str, int], labels: dict[str, Any]) -> str:
    """範囲の下端 (どの品も持っている点) の言葉。"""
    if bd["part"]:
        return f"{_UNIT_PHRASE.get(str(labels.get('unit')), '本体が別に要る品')}の出発点"
    return {maker_evidence.VERIFIED: "作り手を確かめられた品の出発点",
            maker_evidence.COMPANY_ONLY: "会社が分かる品の出発点"}.get(bd["maker_level"], "どの品にも付く出発点")


def explain(sr: ScoreResult) -> dict[str, Any]:
    """点の内訳。``base + plus の合計 = 総合点``、``総合点 + rest = 上端``。

    base_word = 出発点の言葉、plus = 数えた事実 [(軸のアイコン, 言葉, 点)]、more = 書かれていれば足せた事実の言葉、
    rest = その分の点、cap = 上限を低くしている理由 (無ければ空)。"""
    bd, labels = sr.breakdown, sr.labels
    axes = compute_ivs_axes(bd)
    low, top = score_range(bd)
    icon = {k: i for k, i, _ in AXES}
    plus: list[tuple[str, str, int]] = []
    more: list[str] = []
    if low < top:
        learn, long_ = axes["learn"] - 2, (axes["longevity"] - 1) // 2
        names = "・".join((labels.get("edu") or [])[:3])
        if learn:
            plus.append((icon["learn"], f"学べる：{names}" if names else "学べる分野の記載", learn * STEP_POINTS))
        if is_trusted(bd):
            if learn < 3:
                more.append("ほかの学べる分野")
            for key, yes, no in (("split", "別々の遊び方がある", "別の遊び方"),
                                 ("vary", "やるたびに変わる", "毎回変わる遊び")):
                if bd[key]:
                    plus.append((icon["variety"], yes, STEP_POINTS))
                else:
                    more.append(no)
        if long_:
            word = "難しさ・年齢の段階がある" if long_ == 2 else "くり返し遊べる"
            plus.append((icon["longevity"], word, long_ * STEP_POINTS))
        if is_trusted(bd):
            if long_ < 2:
                more.append("難しさの段階")
            if bd["award"]:
                plus.append((icon["maker"], f"{labels.get('award') or '賞'}を受賞", STEP_POINTS))
            else:
                more.append("受賞")
        else:
            if not long_:
                more.append("くり返し遊べること")
            # 賞を受けた部品: 範囲に空きがあるときだけ点になる
            if bd["award"] and low + sum(p for _, _, p in plus) < sr.total_100:
                plus.append((icon["maker"], f"{labels.get('award') or '賞'}を受賞", STEP_POINTS))
        if not is_trusted(bd) and not learn:
            more.append("学べる分野")
    return {"base": low, "base_word": _base_word(bd, labels), "plus": plus, "more": more,
            "rest": top - sr.total_100, "top": top,
            "cap": _cap_reason(bd, labels), "trusted": is_trusted(bd)}


def low_reason(sr: ScoreResult, usual: int) -> str:
    """同じ種類のふつう (``usual``) より低い品にだけ出す、いちばん効いている理由 1 文。"""
    bd = sr.breakdown
    cap = _cap_reason(bd, sr.labels)
    if cap:
        return cap
    if sr.total_100 >= usual:
        return ""
    a = compute_ivs_axes(bd)
    lost = [(3 - (a["learn"] - 2), f"学べる分野の記載が {bd['edu']} つだけ" if bd["edu"] else "学べる分野の記載がない"),
            (5 - a["variety"], "ほかの遊び方の記載がない"),
            ((5 - a["longevity"]) // 2,
             "飾る・使い切りが中心" if bd["end"] else "難しさや年齢の段階の記載がない")]
    n, word = max(lost, key=lambda x: x[0])
    return f"{word}ため" if n else ""


def _cli() -> None:
    from brand_normalizer import normalize
    from collections import Counter
    root = pathlib.Path(__file__).resolve().parent.parent
    hist: Counter = Counter()
    for f in sorted((root / "data" / "articles").glob("*.json")):
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}-B0[A-Z0-9]{8}", f.stem):
            continue
        d = json.loads(f.read_text(encoding="utf-8"))
        p = d.get("product") or {}
        r = calculate(d, normalize(p.get("brand")), repo_root=root)
        hist[r.total_100] += 1
        print(f"{p.get('asin', ''):12} {r.total_100:>4}  {compute_ivs_axes(r.breakdown)}  {str(p.get('name') or '')[:40]}")
    print(sorted(hist.items()))


if __name__ == "__main__":
    _cli()
