"""score_claims.py — 表示する点数と本文の言い切りの食い違いを見つける (navi-brain#165 T1)。

記事ページに出る点数は build 時に ``score_calculator`` が計算する (build_post.py)。
本文 (narrative) は記事生成 AI が書くので、点数と逆向きの言い切りが入りうる
(「安全性の高さも魅力」なのに安全性 2.0、「自信を持って推せる一品です」なのに 59 点)。
このモジュールはその食い違いを数え、数え方を 1 か所に置く。

数える食い違い (どちらも build と同じ計算の点で判定する):

(a) safety_claim — 安全性の軸が ``SAFETY_CLAIM_MAX_AXIS`` (2.6) 以下なのに、本文が
    安全性を強く言い切っている。2.6 は「tier D で認証も無い」(2.0) から
    「tier D + ST/CE 等の認証」(2.6) まで。この軸はページには出ない (navi-brain#291)。
(b) recommend_claim — 総合が ``LOW_TOTAL_MAX`` (60) 以下なのに、本文が強い推奨の
    定型句を使っている。

言い切りの語は誤検出を抑えるため、**それだけで読者が「安全だ」「強く推している」と
受け取る強い表現**に絞る (SAFETY_CLAIM_PATTERNS / RECOMMEND_CLAIM_PATTERNS)。
数えないもの:
- 「安心して遊べる」「安全に配慮」「安全設計」「安全性を兼ね備え」— 角の丸み・素材など
  個別の設計を受けて書かれることが多く、点数と矛盾するとは限らない
- 「おすすめです」「候補に入れたい」「迷わず候補に」— 推奨の強さが弱い
- 「最高の」「間違いなし」単独 — 推奨以外 (「最高の状態で」「喜ぶこと間違いなし」) に多い
- 打ち消し・条件付き (「安全性が高いとは言えない」「安全性が高いかどうか」)

build 時の自動の置き換え (soften_low_score_claims) は、総合が 60 以下の記事で次の 2 つをする。
1. closing にある**完全一致の定型句**を中立の固定文にする (replace_low_score_closing)
2. narrative の全セクションで、推奨を強める語 (「自信を持って」「迷わず」「間違いなく」)
   だけを外す (「自信を持っておすすめできます」→「おすすめできます」)。文の残りは変えない
安全性の言い切りは文脈で意味が変わるので自動では書き換えない (数えるだけ)。
"""
from __future__ import annotations

import pathlib
import re
from dataclasses import dataclass
from typing import Iterator, Optional

import no_score_items
from brand_normalizer import normalize as normalize_brand
from score_calculator import ScoreResult, calculate, compute_ivs_axes, safety_axis

# score_calculator が data/raw を読む既定の場所 (calculate の repo_root 既定と同じ)
REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent

SAFETY_CLAIM_MAX_AXIS = 2.6
LOW_TOTAL_MAX = 60

# (a) 安全性の強い言い切り。(ラベル, 正規表現)。ラベルは集計のキー。
SAFETY_CLAIM_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("安全性が高い", re.compile(
        r"安全性(?:が|は|も|の)?(?:非常に|とても|特に|極めて|かなり)?高[いくさかめ]")),
    ("高い安全性", re.compile(r"(?:非常に|とても|極めて)?高い安全性")),
    ("安全性が抜群", re.compile(
        r"安全性(?:が|は|も|の)?(?:抜群|申し分|折り紙付き|お墨付き|優れ|優秀)")),
    ("安全面で優れる", re.compile(r"安全面(?:で|も|は|に)?(?:も)?(?:優れ|申し分|抜群|安心)")),
    ("安心・安全", re.compile(r"安心(?:[・･]|かつ|で)?安全|安全(?:[・･]|かつ|で)?安心")),
    ("口に入れても安心", re.compile(
        r"(?:口に入れ|舐め|なめ|かじ)ても(?:安心|安全|大丈夫|問題(?:の?ない|なく|ありません))")),
)

# (b) 強い推奨の定型句。
_REC_VERB = r"(?:推|おすすめ|お勧め|オススメ|勧め|すすめ|選べ|選ん|選び)"
RECOMMEND_CLAIM_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("自信を持って推せる", re.compile(rf"自信を(?:持|も)って(?:強く)?(?:{_REC_VERB}|太鼓判)")),
    ("迷わず推せる", re.compile(rf"迷わず(?:導入を)?(?:{_REC_VERB}|買)")),
    ("太鼓判", re.compile(r"太鼓判を押")),
    ("間違いなく推せる", re.compile(rf"間違いなく(?:{_REC_VERB}|買って損)")),
    ("文句なし", re.compile(rf"文句なし(?:に|の)?(?:{_REC_VERB}|一品|逸品)")),
    # 2026-12-22 に足した分。「迷わず候補に入れたい」は弱い言い方なので対象にしない (テストで固定)
    ("自信を持って贈れる", re.compile(r"自信を(?:持|も)って(?:贈|プレゼント)")),
    ("間違いなく喜ばれる", re.compile(
        r"間違いなく(?:買い(?![替え足物換求])|喜(?:ば|ぶ|ん)|思い出に残|[^、。]{0,10}心を(?:掴|つか))")),
)

# 言い切りの直後にこれが来たら、打ち消し・条件付き・問いかけなので数えない
# (「安全性が高いとは言えない」「口に入れても安全か」「舐めても大丈夫な素材か？」)。
_NEGATION_AFTER = re.compile(
    r"^.{0,4}(?:とは(?:言|い)え|とは限[らり]|かどうか|わけでは|ではな|ではありません|とまでは)"
    r"|^(?:は|も)?(?:ない|なかっ|ありません|できな|できません|しない|しません)"
    r"|^.{0,6}?か(?:[」』？?、。]|どうか|と(?:心配|不安|悩|気)|不安|心配|迷|悩)")

# 安全性の語のあとにこれが来たら、商品の主張ではなく読者の選び方の話
# (「安全性の高さを重視するご家庭」「安全性が高いものを選ぶ」) なので数えない。
_SAFETY_GENERIC_AFTER = re.compile(
    r"^.{0,6}(?:重視|求め|優先|選び|選ぶ|選ん|大切|重要|気にする|気になる|チェック|確かめ|確認)")

# closing の完全一致の定型句 → 総合が低い記事で使う中立の固定文。
# 集計 (2026-11-13・ASIN ごとに最新の記事・総合 60 以下) で closing に多かったもの
# だけを載せる。前の語句 (「…の方には、」「…として」) にそのままつながる形にしてある。
# 置き換え後の文は RECOMMEND_CLAIM_PATTERNS に当たらない (テストで固定)。
CLOSING_REPLACEMENTS: tuple[tuple[str, str], ...] = (
    ("自信を持って推せる一品です。", "検討する価値のある一品です。"),
    ("自信を持って強く推せる一品です。", "検討する価値のある一品です。"),
    ("自信を持っておすすめできる一品です。", "検討する価値のある一品です。"),
    ("自信を持って推せるアイテムです。", "検討する価値のあるアイテムです。"),
    ("自信を持っておすすめできます。", "候補の一つとして検討できます。"),
    ("迷わず推せる一品です。", "検討する価値のある一品です。"),
)

# 推奨を強める語。RECOMMEND_CLAIM_PATTERNS に当たった語句 (前後は確かめ済み) の頭から外す。
# 「太鼓判」「文句なし」は外すと文が壊れるので対象にしない (数えるだけ)。
_INTENSIFIER = re.compile(r"^(?:自信を(?:持|も)って(?:強く)?|迷わず|間違いなく)")

NARRATIVE_SECTIONS = (
    "lead", "why_this_product", "gift_appeal", "daily_use",
    "safety_note", "closing", "how_to_choose",
)

# 生成前のプロンプト (build_jules_prompt._score_note) で「書かない表現」として示す例。
SAFETY_CLAIM_EXAMPLES = ("「安全性が高い」「高い安全性」「安全性は抜群」「安全面で優れる」"
                         "「安心・安全」「口に入れても安心」")
RECOMMEND_CLAIM_EXAMPLES = ("「自信を持って推せる」「迷わず選べる」「太鼓判」"
                            "「間違いなくおすすめ」「間違いなく喜ばれる」「文句なし」")

_SENTENCE_SPLIT = re.compile(r"(?<=[。！？!?])")


@dataclass(frozen=True)
class ScoreView:
    """総合点と軸の点。安全性の軸はページには出ない (navi-brain#291)。言い切りの検査だけに使う。"""
    total_100: int
    axes: dict

    @property
    def safety(self) -> float:
        return float(self.axes.get("safety", 5.0))


@dataclass(frozen=True)
class ClaimHit:
    kind: str       # "safety_claim" | "recommend_claim"
    label: str      # SAFETY_CLAIM_PATTERNS / RECOMMEND_CLAIM_PATTERNS のラベル
    section: str    # narrative のキー
    phrase: str     # 当たった語句
    sentence: str   # 当たった文


def view_from_result(sr: ScoreResult) -> ScoreView:
    return ScoreView(total_100=int(sr.total_100), axes={
        **compute_ivs_axes(sr.breakdown), "safety": safety_axis(sr.breakdown)})


def compute_view(article: dict, repo_root: Optional[pathlib.Path] = None) -> Optional[ScoreView]:
    """build と同じ計算で点を出す。ブランドが無い記事は build も点を出さないので None。

    build はこのあと価格の日次観測で product の価格を上書きしてから計算するので、
    生の記事 JSON から出す総合点はコスパの軸の分だけページとずれうる
    (安全性の軸はブランドと certifications だけで決まるのでずれない)。
    """
    product = article.get("product")
    if not isinstance(product, dict):
        return None
    raw_brand = product.get("brand")
    if not raw_brand or no_score_items.is_no_score(product.get("asin")):
        return None  # 紙の絵本・おもちゃではない品は点を付けない (navi-brain#291)
    sr = calculate(article, normalize_brand(raw_brand), asin=product.get("asin"),
                   repo_root=repo_root)
    return view_from_result(sr)


def iter_sections(article: dict) -> Iterator[tuple[str, str]]:
    """narrative の (キー, 段落) を返す。値は文字列か文字列の配列。"""
    narrative = article.get("narrative")
    if not isinstance(narrative, dict):
        return
    keys = list(NARRATIVE_SECTIONS) + sorted(k for k in narrative if k not in NARRATIVE_SECTIONS)
    for key in keys:
        value = narrative.get(key)
        items = value if isinstance(value, list) else [value]
        for item in items:
            if isinstance(item, str) and item:
                yield key, item
    # 読み物の本文がある記事では、それがページに出る本文 (navi-brain#287)
    story = article.get("story")
    if isinstance(story, dict):
        for text in _story_texts(story):
            yield "story", text


def _story_texts(story: dict) -> Iterator[str]:
    for sec in story.get("sections") or []:
        if not isinstance(sec, dict):
            continue
        for part in [sec] + [s for s in sec.get("subsections") or [] if isinstance(s, dict)]:
            for key in ("heading", "body"):
                if isinstance(part.get(key), str) and part[key]:
                    yield part[key]


def iter_verdict_sections(article: dict) -> Iterator[tuple[str, str]]:
    """narrative の外で、推奨の言い切りがページに出る欄 (締めの所感・結論の見出し)。"""
    value = article.get("editorial_comment")
    if isinstance(value, str) and value:
        yield "editorial_comment", value
    verdict = article.get("verdict")
    if isinstance(verdict, dict) and isinstance(verdict.get("headline"), str):
        yield "verdict.headline", verdict["headline"]


def _sentences(text: str) -> Iterator[str]:
    for s in _SENTENCE_SPLIT.split(text):
        s = s.strip()
        if s:
            yield s


def _match(patterns, sentence: str, generic_after=None) -> Iterator[tuple[str, str]]:
    for label, rx in patterns:
        for m in rx.finditer(sentence):
            rest = sentence[m.end():]
            if _NEGATION_AFTER.match(rest):
                continue
            if generic_after is not None and generic_after.match(rest):
                continue
            yield label, m.group(0)


def find_claims(article: dict, view: Optional[ScoreView]) -> list[ClaimHit]:
    """点数と食い違う言い切りを返す。点が無い (view=None) 記事は空。"""
    if view is None:
        return []
    check_safety = view.safety <= SAFETY_CLAIM_MAX_AXIS
    check_rec = view.total_100 <= LOW_TOTAL_MAX
    if not (check_safety or check_rec):
        return []
    hits: list[ClaimHit] = []
    for section, text in iter_sections(article):
        for sentence in _sentences(text):
            if check_safety:
                for label, phrase in _match(SAFETY_CLAIM_PATTERNS, sentence,
                                             _SAFETY_GENERIC_AFTER):
                    hits.append(ClaimHit("safety_claim", label, section, phrase, sentence))
            if check_rec:
                for label, phrase in _match(RECOMMEND_CLAIM_PATTERNS, sentence):
                    hits.append(ClaimHit("recommend_claim", label, section, phrase, sentence))
    if check_rec:
        for section, text in iter_verdict_sections(article):
            for sentence in _sentences(text):
                for label, phrase in _match(RECOMMEND_CLAIM_PATTERNS, sentence):
                    hits.append(ClaimHit("recommend_claim", label, section, phrase, sentence))
    return hits


# 誰の説明・声かを書いてある文は、記事の言い切りに数えない (本文の外の欄だけで使う)。
_ATTRIBUTED = re.compile(r"説明|記載|明記|案内|紹介|とされ|(?:という|との)声")


def iter_outside_sections(article: dict) -> Iterator[tuple[str, str]]:
    """narrative の外で、記事の書き手が書いてページや検索結果に出る欄。

    product.features (販売ページの特徴) と FAQ の質問文は、記事の主張ではないので返さない。
    """
    def _dict(value) -> dict:
        return value if isinstance(value, dict) else {}

    def _items(value) -> list:
        return value if isinstance(value, list) else [value]

    product, persona, signals = (_dict(article.get(k))
                                 for k in ("product", "persona_fit", "review_signals"))
    rows = [("meta_description", article.get("meta_description")),
            ("review_signals.summary_one_line", signals.get("summary_one_line"))]
    rows += [("faq.answer", _dict(x).get("answer")) for x in _items(article.get("faq"))]
    rows += [("claims.claim", _dict(x).get("claim")) for x in _items(article.get("claims"))]
    rows += [("product.pros", x) for x in _items(product.get("pros"))]
    rows += [("persona_fit.recommended_for", x) for x in _items(persona.get("recommended_for"))]
    rows += [("review_signals.high_points", _dict(x).get("text"))
             for x in _items(signals.get("high_points"))]
    rows += [("review_signals.segment_voices", _dict(x).get("summary"))
             for x in _items(signals.get("segment_voices"))]
    rows += list(iter_verdict_sections(article))
    for section, text in rows:
        if isinstance(text, str) and text:
            yield section, text


def find_outside_safety_claims(article: dict, view: Optional[ScoreView]) -> list[ClaimHit]:
    """安全性の点が低い記事で、narrative の外に残る安全の言い切りを返す (#4828。数えるだけ)。"""
    if view is None or view.safety > SAFETY_CLAIM_MAX_AXIS:
        return []
    return [ClaimHit("outside_safety_claim", label, section, phrase, sentence)
            for section, text in iter_outside_sections(article)
            for sentence in _sentences(text) if not _ATTRIBUTED.search(sentence)
            for label, phrase in _match(SAFETY_CLAIM_PATTERNS, sentence, _SAFETY_GENERIC_AFTER)]


def replace_low_score_closing(article: dict, view: Optional[ScoreView]) -> int:
    """総合が LOW_TOTAL_MAX 以下なら、closing の定型句を中立の固定文にする。

    article を直接書き換え、置き換えた箇所の数を返す。置き換えるのは
    CLOSING_REPLACEMENTS の完全一致だけ (それ以外の言い切りは触らない)。
    """
    if view is None or view.total_100 > LOW_TOTAL_MAX:
        return 0
    narrative = article.get("narrative")
    if not isinstance(narrative, dict):
        return 0
    closing = narrative.get("closing")

    def _sub(text: str) -> tuple[str, int]:
        n = 0
        for old, new in CLOSING_REPLACEMENTS:
            c = text.count(old)
            if c:
                text = text.replace(old, new)
                n += c
        return text, n

    total = 0
    if isinstance(closing, str):
        narrative["closing"], total = _sub(closing)
    elif isinstance(closing, list):
        out = []
        for item in closing:
            if isinstance(item, str):
                item, n = _sub(item)
                total += n
            out.append(item)
        narrative["closing"] = out
    return total


def _drop_intensifiers(text: str) -> tuple[str, int]:
    """強い推奨の語句から、強める語だけを外す。打ち消し・問いかけの文は find_claims と同じく触らない。"""
    n = 0
    out = []
    for sentence in _SENTENCE_SPLIT.split(text):
        spans = set()  # 同じ語に 2 つの型が当たっても 1 回だけ外す
        for _label, rx in RECOMMEND_CLAIM_PATTERNS:
            for m in rx.finditer(sentence):
                if _NEGATION_AFTER.match(sentence[m.end():]):
                    continue
                head = _INTENSIFIER.match(m.group(0))
                if head:
                    spans.add((m.start(), m.start() + head.end()))
        for start, end in sorted(spans, reverse=True):
            sentence = sentence[:start] + sentence[end:]
        n += len(spans)
        out.append(sentence)
    return "".join(out), n


def soften_low_score_claims(article: dict, view: Optional[ScoreView]) -> int:
    """総合が LOW_TOTAL_MAX 以下の記事で、強い推奨を弱める (build の描画前に呼ぶ)。

    article を直接書き換え、変えた箇所の数を返す。closing の定型句の置き換えを先に行い、
    残った強い推奨は全セクションと締めの所感・結論の見出しで、強める語だけを外す。
    """
    total = replace_low_score_closing(article, view)
    if view is None or view.total_100 > LOW_TOTAL_MAX:
        return total
    for section, text in list(iter_verdict_sections(article)):
        text, n = _drop_intensifiers(text)
        total += n
        if section == "editorial_comment":
            article["editorial_comment"] = text
        else:
            article["verdict"]["headline"] = text
    narrative = article.get("narrative")
    if not isinstance(narrative, dict):
        return total
    for key, value in list(narrative.items()):
        if isinstance(value, str):
            narrative[key], n = _drop_intensifiers(value)
            total += n
        elif isinstance(value, list):
            items = []
            for item in value:
                if isinstance(item, str):
                    item, n = _drop_intensifiers(item)
                    total += n
                items.append(item)
            narrative[key] = items
    return total
