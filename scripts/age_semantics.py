"""対象年齢の読み取りで、数字以外の手がかりを扱う共有ルール (#9186)。

build_post.py (front matter の age_min_months) と build_feature_lists.py
(特集リスト・価格ダッシュボード・年齢別 hub) の両方から使う。2 つの読み取り
処理で結果が食い違わないよう、規則はここにだけ書く。

- min_months_from_words: 数字の無い年齢表記 (「小学生以上」「大人向け」) を月齢にする
- is_seasonal_decoration: 節句・正月の飾り物か。「0歳〜」は遊ぶ年齢ではなく初節句を
  迎える赤ちゃんを指すので、対象年齢を持たない (年齢で絞る機能に出さない) 扱いにする
- override_age_months: data/age_overrides.json に人が確かめて書いた対象年齢。
  記事 json の年齢表記より優先する
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

AGE_OVERRIDES_PATH = Path(__file__).resolve().parent.parent / "data" / "age_overrides.json"

# 18 歳。これ以上は大人向け (年齢別 hub・診断の対象外)。
ADULT_AGE_MONTHS = 216

# 数字の無い表記だけに使う (数字があればそちらを優先する)。複数当たれば最小を取る
# (「幼児〜小学生」は 36)。「子供から大人まで」は大人向けとは読まない。
_AGE_WORDS: tuple[tuple[re.Pattern[str], int], ...] = (
    (re.compile(r"大人向け|大人用|成人向け"), ADULT_AGE_MONTHS),
    (re.compile(r"高校生(?!未満)"), 180),
    (re.compile(r"中学生(?!未満)"), 144),
    (re.compile(r"小学生(?!未満)"), 72),
    (re.compile(r"幼児(?!未満)"), 36),
)

# 「小学3年生」「小学1〜4年生」。1 年生 = 6 歳
_GRADE_RE = re.compile(r"小学(?:校)?\s*([1-6１-６])\s*(?:[〜～~\-－ー・]\s*[1-6１-６]\s*)?年(?!生?未満)")

# 商品名で判定する。Amazon のカテゴリ (兜飾り・こいのぼり・つるし雛 等) は、
# 「正月飾り」に福笑い、「季節用品」に水鉄砲のような遊び道具も入っているので使わない。
# 「ひな祭り」の工作キットや福笑い・かるた・こまは遊び道具なので当てない。
_SEASONAL_DECORATION_RE = re.compile(
    r"五月人形|兜飾り|鎧飾り|雛飾り|雛人形|ひな人形|つるし雛|つるし飾り"
    r"|こいのぼり|鯉のぼり|鯉飾り|鏡餅|陣羽織|破魔弓|弓太刀|節句飾り"
    r"|飾り.{0,3}羽子板|羽子板飾り|しめ飾り|門松"
)


def min_months_from_words(text: Any) -> int | None:
    """数字の無い年齢表記から最小月齢を読む。読めなければ None。"""
    if not text:
        return None
    s = str(text)
    found = [months for rx, months in _AGE_WORDS if rx.search(s)]
    found += [72 + 12 * (int(m[1]) - 1) for m in _GRADE_RE.finditer(s)]
    return min(found) if found else None


def is_seasonal_decoration(*names: Any) -> bool:
    """商品名 (name / name_full 等) のどれかが節句・正月の飾り物を指しているか。"""
    return any(n and _SEASONAL_DECORATION_RE.search(str(n)) for n in names)


@lru_cache(maxsize=None)
def _load_overrides(path: str) -> dict[str, int]:
    p = Path(path)
    if not p.exists():
        return {}
    data = json.loads(p.read_text(encoding="utf-8"))
    out: dict[str, int] = {}
    for asin, entry in (data.get("overrides") or {}).items():
        months = entry.get("age_min_months") if isinstance(entry, dict) else None
        # 出典の無い値は使わない (推測で埋めないための約束。#9186)
        if isinstance(months, int) and months >= 0 and entry.get("source"):
            out[str(asin).upper()] = months
    return out


def override_age_months(raw: dict[str, Any], path: Path | None = None) -> int | None:
    """記事 json の ASIN に、data/age_overrides.json の確認済み年齢があれば返す。"""
    product = raw.get("product") or {}
    asin = product.get("asin") if isinstance(product, dict) else None
    if not asin:
        return None
    return _load_overrides(str(path or AGE_OVERRIDES_PATH)).get(str(asin).upper())


# FAQ の答えで「公式の対象年齢の記載は無い」と言っている文 (#9217)。
# 例: 「明確な対象年齢の記載はありませんが」「公式の対象年齢は明記されていませんが」
#     「対象年齢は特に明記されていませんが」「明確な対象年齢の下限は記載されていませんが」
# 誤検知よけ: 「上限年齢の記載はありません」(下限は書いてある) は拾わない。主語と「記載」の
# 間に数字があれば年齢を言い切っている文 (「3歳以上と明記されており、…ありません」) なので
# 拾わない。「記載」と否定の間に読点を挟ませない (「記載があり、問題はありません」)。
_NO_OFFICIAL_AGE_RE = re.compile(
    r"(?<!上限)(?<!下限)(対象年齢|推奨年齢|年齢)(?!別)[^。\d０-９]{0,20}"
    r"(記載|明記|表記|公表|明示|設定|指定|定め)[^。、]{0,10}"
    r"(なし|無し|ありません|ございません|されていません|されておらず|されていない|がない|が無い|はない|は無い|はなく)"
)


def faq_says_no_official_age(raw: dict[str, Any]) -> bool:
    """記事 json の FAQ (faq / faq_extended) が「公式の対象年齢の記載は無い」と答えているか。"""
    for key in ("faq", "faq_extended"):
        for item in raw.get(key) or []:
            if isinstance(item, dict) and _NO_OFFICIAL_AGE_RE.search(str(item.get("answer") or "")):
                return True
    return False


def months_label(months: int) -> str:
    """月齢を「6歳以上」「18ヶ月以上」の表記にする。"""
    if months % 12 == 0:
        return f"{months // 12}歳以上"
    return f"{months}ヶ月以上"


def override_age_label(raw: dict[str, Any], path: Path | None = None) -> str | None:
    """data/age_overrides.json の確認済み年齢を表示用の文字列で返す (無ければ None)。

    override は age_min_months (一覧・年齢で絞る機能) だけでなく、記事ページの
    「対象年齢」の表示と知育スコアにも効かせる (#9217。片方だけ直っていた)。
    """
    months = override_age_months(raw, path)
    return months_label(months) if months is not None else None


# 出典がお店の販売ページのとき。メーカーの公式で見つからず、販売ページの年齢を採った例外がある
_SHOP_HOSTS = ("amazon.co.jp", "rakuten.co.jp", "shopping.yahoo.co.jp")


def age_source_label(source: Any) -> str:
    """確認済み年齢の出典の URL から、年齢に添える出どころを返す。"""
    host = (urlparse(str(source or "")).hostname or "").lower()
    if any(host == h or host.endswith("." + h) for h in _SHOP_HOSTS):
        return "販売ページの表示"
    return "メーカー公表"


def override_age_source(raw: dict[str, Any], path: Path | None = None) -> str | None:
    """確認済み年齢の出どころ (「メーカー公表」か「販売ページの表示」)。無ければ None。"""
    if override_age_months(raw, path) is None:
        return None
    data = json.loads(Path(path or AGE_OVERRIDES_PATH).read_text(encoding="utf-8"))
    asin = str(raw["product"]["asin"]).upper()
    entry = next(v for k, v in data["overrides"].items() if str(k).upper() == asin)
    return age_source_label(entry.get("source"))


def _product_age_text(raw: dict[str, Any]) -> str:
    product = raw.get("product") if isinstance(raw.get("product"), dict) else {}
    return str(product.get("target_age") or product.get("age_range")
               or product.get("age") or product.get("age_band") or "").strip()


_AGE_NUMBER_RE = re.compile(r"\d\s*(?:歳|才|ヶ月|か月|カ月|ケ月|ヵ月|月)")
_NAME_FULL_AGE_RE = re.compile(r"(\d+)\s*(歳|才|ヶ月|ヶ月以上|歳以上)")


def has_age_text(text: Any) -> bool:
    """年齢を言っている文字列か (「3歳〜」「幼児」は真、「対象年齢の記載なし」「全年齢」は偽)。"""
    if not text:
        return False
    import unicodedata
    s = unicodedata.normalize("NFKC", str(text))
    return bool(_AGE_NUMBER_RE.search(s)) or min_months_from_words(s) is not None


def _spec_lines(specs: dict[str, Any]) -> list[str]:
    other = specs.get("other") or []
    if isinstance(other, str):  # 1 行だけ文字列で入っている記事もある
        other = [other]
    return [s for s in other if isinstance(s, str) and ("年齢" in s or "才" in s)]


def article_age_text(raw: dict[str, Any]) -> Any:
    """記事 JSON から対象年齢の文字列を拾う。ページの年齢 (front matter の age_min_months・
    冒頭) と知育スコアが同じ文字列を使うよう、順番はここにだけ書く。

    product の target_age → age_range → age → age_band、無ければ persona_fit /
    technical_specs の age_range、technical_specs.other の年齢らしい行、
    最後に name_full の「N歳」。
    """
    product = raw.get("product") if isinstance(raw.get("product"), dict) else {}
    found = (product.get("target_age") or product.get("age_range")
             or product.get("age") or product.get("age_band") or "")
    if found:
        return found
    persona = raw.get("persona_fit") if isinstance(raw.get("persona_fit"), dict) else {}
    specs = raw.get("technical_specs") if isinstance(raw.get("technical_specs"), dict) else {}
    found = persona.get("age_range") or specs.get("age_range") or ""
    if found:
        return found
    lines = _spec_lines(specs)
    if lines:
        return lines[0]
    name_full = product.get("name_full")
    if name_full:
        m = _NAME_FULL_AGE_RE.search(str(name_full))
        if m:
            return m.group(0)
    return ""


def spec_age_text(raw: dict[str, Any]) -> str:
    """基本スペック表 (technical_specs) にある年齢の行 (「対象年齢: 6才以上」)。無ければ空。"""
    specs = raw.get("technical_specs") if isinstance(raw.get("technical_specs"), dict) else {}
    if specs.get("age_range"):
        return str(specs["age_range"]).strip()
    lines = _spec_lines(specs)
    return lines[0].strip() if lines else ""


def persona_only_age_text(raw: dict[str, Any]) -> str:
    """年齢が書き手の「こんな方へ」(persona_fit.age_range) にしか無いとき、その文字列。

    商品の項目 (product.target_age 等) にも基本スペック表にも年齢が無い記事は、
    冒頭の年齢が書き手の見立てでしかない。Amazon の表記を読めた 3 本のうち 2 本は
    食い違っていた (2026-12-06)。この場合は目安として扱う。
    「対象年齢の記載なし」のような年齢でない文字列は空を返す。
    """
    if _product_age_text(raw) or has_age_text(spec_age_text(raw)):
        return ""
    persona = raw.get("persona_fit") if isinstance(raw.get("persona_fit"), dict) else {}
    text = str(persona.get("age_range") or "").strip()
    return text if has_age_text(text) else ""


def age_is_estimate(raw: dict[str, Any], path: Path | None = None) -> bool:
    """記事 json の対象年齢が、メーカーの表記ではなく生成時の目安か (#9217)。

    FAQ が「公式の記載は無い」と答えているか、年齢が書き手の「こんな方へ」にしか
    無くて、data/age_overrides.json に出典付きの値も無いとき真。真なら、ページの
    「対象年齢」は目安と書き、知育スコアも明記扱いにしない (推測で埋めないための約束。#9186)。
    """
    if override_age_months(raw, path) is not None:
        return False
    return faq_says_no_official_age(raw) or bool(persona_only_age_text(raw))


# Amazon の商品情報 (amazon.json の title / features) の「対象年齢: 3歳以上」「対象年齢 6才から」
# 「対象年齢】24ヶ月から」。下限だけを読む: 上限の表記 (「お誕生~36カ月」「3歳未満」「36ヶ月まで」)、
# 「1歳半」(「1.5歳」は読む)、数の後ろにすぐ別の数が続くものは読まない (「3歳以上 6歳まで」の 3 歳は下限なので読む)。
_AMAZON_AGE_RE = re.compile(
    r"(?:対象|適用|推奨)年齢(?:目安)?\s*(?:</?b>)?\s*[:：】\]]?\s*(?:は\s*)?(?:</?b>)?\s*(\d{1,2}(?:\.5)?)\s*(歳|才|ヶ月|か月|カ月|ケ月|ヵ月|月)"
    r"\s*(?:以上|から|〜|~|-)?(?!\s*\d)(?!\s*(?:半|未満|まで))")

# 「対象年齢」の語が無い書き方 (navi-brain#305)。題名の「6歳以上」と、「6歳以上推奨」だけを読む。
# 「3 4 5 6 7 8歳以上」のような年齢の羅列と「3〜6歳以上」は下限が決まらないので読まない。
# features の「7歳以上: 立体的な作品」は遊び方の説明のことがあるので、「推奨」が付くときだけ読む。
_BARE_AGE = r"(?<![\d.])(?<!\d[\s、,・/~〜\-])(\d{1,2}(?:\.5)?)\s*(歳|才)\s*以上"
_TITLE_AGE_RE = re.compile(_BARE_AGE)
_RECOMMENDED_AGE_RE = re.compile(_BARE_AGE + r"\s*(?:を\s*)?推奨")
# 「3歳〜6歳以上」「3, 4, 5歳以上」のように、前に別の年齢が続いている物も下限が決まらない
_AGE_BEFORE_RE = re.compile(r"\d\s*(?:歳|才|[ヶかカケヵ]?月)?\s*(?:から)?[\s、,・/~〜\-]*$")
# 「対象年齢1〜5歳未満」のような幅。別の行に別売り品の「対象年齢は3才以上」があると取り違えるので、
# 幅も書いてある商品の「対象年齢は」は読まない (アイデス トミカ 変形ドライブピット)
_AGE_RANGE_RE = re.compile(r"(?:対象|適用|推奨)年齢[^\d。]{0,6}\d{1,2}(?:\.5)?\s*(?:歳|才)?\s*[〜~\-]\s*\d{1,2}\s*(?:歳|才)")


def amazon_min_months(item: dict[str, Any] | None) -> tuple[int, str] | None:
    """Amazon の商品情報に書かれた対象年齢の下限 (月齢, 引用) 。

    読めない・食い違う値が 2 つ以上あるときは None (推測で決めない)。
    品質ゲート (記事の年齢が Amazon より低くないか) が使う。
    """
    import unicodedata

    if not isinstance(item, dict):
        return None
    title = item.get("title")
    features = item.get("features") if isinstance(item.get("features"), list) else []

    def _read(pattern: re.Pattern[str], texts: list[Any], bare: bool = False) -> dict[int, str]:
        found: dict[int, str] = {}
        for t in texts:
            if isinstance(t, str):
                t = unicodedata.normalize("NFKC", t)
                for m in pattern.finditer(t):
                    if bare and _AGE_BEFORE_RE.search(t[:m.start()]):
                        continue
                    n = int(float(m.group(1)) * (12 if m.group(2) in ("歳", "才") else 1))
                    found.setdefault(n, m.group(0))
        return found

    found = _read(_AMAZON_AGE_RE, [title, *features])
    if any("は" in quote for quote in found.values()) and any(
            isinstance(t, str) and _AGE_RANGE_RE.search(unicodedata.normalize("NFKC", t))
            for t in [title, *features]):
        return None
    if not found:
        found = _read(_TITLE_AGE_RE, [title], True) | _read(_RECOMMENDED_AGE_RE, features, True)
    if len(found) != 1:
        return None
    return next(iter(found.items()))


def parse_min_months(age_range: str | None) -> int | None:
    """persona_fit.age_range 文字列から最小推奨年齢を月数で抽出。

    例: "3歳以上"/"3歳〜"/"3歳" → 36, "1歳6ヶ月〜"/"1.5歳"/"1歳半" → 18,
    "6ヶ月〜" → 6, "対象年齢の記載なし" → None。複数表記 (歳半=.5歳=6ヶ月) を吸収。
    数字の無い "小学生以上" → 72 / "大人向け" → 216 は age_semantics の規則で読む (#9186)。
    """
    if not age_range:
        return None
    s = age_range.strip()
    if "記載" in s or "なし" in s:
        # 「対象年齢の記載なし（小学生以上推奨）」のように、言葉で補っている物だけ読む
        return min_months_from_words(s)
    s = s.replace("歳半", ".5歳").replace("才", "歳")
    # 文字列の先頭に近い年齢表記を採る。範囲 (「6ヶ月〜3歳」「6〜12歳」) は下限が
    # 先に書かれるので、表記の種類ごとに優先順を付けて探すと上限を拾ってしまう
    # (「6ヶ月〜3歳」が「N歳」形式に先に当たって 36 になっていた)。
    m = _AGE_EXPR_RE.search(s)
    if m:
        if m.group("ym_y") is not None:  # 「N歳Mヶ月」
            return int(m.group("ym_y")) * 12 + int(m.group("ym_m"))
        if m.group("y") is not None:  # 「N歳」「N.5歳」「N〜M歳」
            return int(round(float(m.group("y")) * 12))
        return int(m.group("m"))  # 「Nヶ月」(「カ月」「ヵ月」「ケ月」の表記揺れも読む。#9217)
    return min_months_from_words(s)


# parse_min_months 用。同じ位置で複数の形に当たるときは左の選択肢が勝つ
# (「1歳6ヶ月」を「1歳」と読まないよう「N歳Mヶ月」を先に置く)。
# 「N〜M歳」「N〜Mヶ月」は単位が後ろの数字にしか付かないので、下限 N を同じ単位で読む。
_AGE_RANGE_TAIL = r"(?:[〜~～\-－]\s*\d+(?:\.\d+)?\s*)?"
_AGE_EXPR_RE = re.compile(
    r"(?P<ym_y>\d+)\s*歳\s*(?P<ym_m>\d+)\s*[ヶケかカヵ]?月"
    r"|(?P<y>\d+(?:\.\d+)?)\s*" + _AGE_RANGE_TAIL + r"歳"
    r"|(?P<m>\d+)\s*" + _AGE_RANGE_TAIL + r"[ヶケかカヵ]?月"
)


def age_min_months_from_article(raw: dict[str, Any]) -> int | None:
    """記事 json (raw dict全体) から対象年齢の最小月数を抽出する。

    フィールド優先順は build_post.py L2668-2699 (raw_age 抽出部) と同じ:
    product.target_age or product.age_range -> persona_fit.age_range ->
    technical_specs.age_range。build_post.py 自体は変更しない (仕様固定)。
    節句・正月の飾り物は対象年齢を持たない扱い (None) にする (#9186、build_post と同じ)。
    data/age_overrides.json の確認済みの年齢があれば、それを最優先する。
    """
    override = override_age_months(raw)
    if override is not None:
        return override
    if is_seasonal_decoration(*seasonal_names(raw)):
        return None
    product = raw.get("product") or {}
    age_range = (
        product.get("target_age")
        or product.get("age_range")
        or (raw.get("persona_fit") or {}).get("age_range")
        or (raw.get("technical_specs") or {}).get("age_range")
    )
    return parse_min_months(age_range)


# FAQ の「対象年齢は (メーカー公式で) N歳」。「N歳Mヶ月」「N歳半」も読む。
# 「4歳または5歳以上」のような書き方は先に出る方を読む。
_FAQ_AGE_RE = re.compile(
    r"(?:対象|推奨)年齢は[、\s]*(?:(?:メーカー)?(?:公式|一般的)?(?:の(?:情報|表記))?(?:で|に)?は?[、\s]*)?(?:生後)?\s*"
    r"(\d{1,2}(?:\.5)?)\s*(?:(歳|才)\s*(半|(\d{1,2})\s*[ヶかカケヵ]月)?|[ヶかカケヵ]月)"
    r"(?!\s*(?:半|\d|未満|まで|以下|では?なく|じゃなく|[(（][^)）]{0,10}[)）]\s*(?:未満|まで|以下)))")


def faq_age_months(answer: Any) -> tuple[int, str] | None:
    """FAQ の答えが言っている対象年齢の下限 (月齢, 引用)。言っていなければ None。"""
    import unicodedata

    m = _FAQ_AGE_RE.search(unicodedata.normalize("NFKC", str(answer or "")))
    if not m:
        return None
    if not m.group(2):
        return int(float(m.group(1))), m.group(0)
    months = int(float(m.group(1)) * 12)
    if m.group(3):
        months += 6 if m.group(3) == "半" else int(m.group(4))
    return months, m.group(0)


def faq_age_conflicts(faq: Any, months: int | None) -> list[str]:
    """ページの対象年齢 (月齢) と違う年齢を答えている FAQ の引用。

    年齢の欄だけ直して FAQ (記事 JSON の faq と .seo.json の faq_extended) を直し忘れると、
    同じページに 2 つの年齢が出る (navi-brain#305)。
    """
    if months is None or not isinstance(faq, list):
        return []
    found = []
    for item in faq:
        age = faq_age_months(item.get("answer")) if isinstance(item, dict) else None
        if age and age[0] != months:
            found.append(age[1])
    return found


def seasonal_names(raw: dict[str, Any]) -> tuple[Any, ...]:
    """記事 json から、is_seasonal_decoration に渡す商品名を集める。"""
    product = raw.get("product") or {}
    if not isinstance(product, dict):
        product = {}
    return (product.get("name"), product.get("name_full"), raw.get("product_name"))
