"""記事の各セクションで、どの段落を「要点」として目立たせるかを決める (navi-brain#165 R1)。

narrative の配列は 1 要素目が問いかけ・前置きで、答えが 2 要素目にあることが多い。
1 要素目が前置きなら 2 要素目を要点にし、判断に迷うときは何も飾らない。
本文の文字・順番は変えない (テンプレートが span で包むだけ)。
"""

from __future__ import annotations

import re

# 前置きだと言える形 (問いかけ・話題の予告)
_PREAMBLE_RE = re.compile(
    r"(?:"
    # 問いかけ
    r"(?:でしょうか|ませんか|ますか|ですか|のか|だろうか)[。？?]?$"
    r"|[？?]$"
    # 読者の悩みを言うだけの文
    r"|(?:方|こと|場面|ご家庭|保護者)[^。]{0,6}(?:多い|少なくない|ある)(?:はず|でしょう|のでは|ものです|と思います|かもしれません)(?:です)?(?:よね|ね)?。?$"
    r"|(?:方|ご家庭|保護者の方)も(?:多い|少なくない)です(?:よね|ね)。?$"
    # 「気になるところです」「確かめておきたいポイントです」
    r"|(?:気になる|気がかりな|知りたい|迷いやすい|悩みやすい|おきたい)(?:ところ|ポイント|点)(?:です|でしょう|になります|ですよね|ですね)(?:よね|ね)?。?$"
    r"|(?:おきたい|気になる)ものです(?:よね|ね)?。?$"
    # 引用した問い (「喜ばれるか」と心配な方も…)、「〜かが課題になります」
    r"|か[」』](?:と|という|は|が|も)[^。]*。?$"
    r"|かが(?:課題|ポイント|鍵|カギ|重要|大切|気になる)[^。]{0,8}。?$"
    # 「〜な方もいるはずです」「心配されるかもしれません」
    r"|(?:方|ご家庭|保護者の方)も(?:いる|いらっしゃる|おられる)(?:はず|でしょう|かもしれません)(?:です)?(?:よね|ね)?。?$"
    r"|(?:心配|不安|気に)[^。]{0,8}かもしれません。?$"
    # 「確かめたい点です」「重要な確認事項です」
    r"|(?:確かめたい|確認したい|気を配りたい|チェックしたい|見極めたい|押さえたい)(?:ところ|ポイント|点)(?:です|になります)(?:よね|ね)?。?$"
    r"|(?:重要|大切)な(?:確認事項|確認ポイント|チェックポイント)です。?$"
    # 話題の予告
    r"|(?:見て|考えて|整理して|確認して|解説して)(?:いきましょう|いきます|みましょう)。?$"
    r"|(?:ご紹介|ご説明|解説)(?:します|していきます)。?$"
    r")"
)

# 一般論の判断軸 (「〜を選ぶ際は…が大切な判断軸になります」)。本品の話をしていなければ前置き
_CRITERIA_RE = re.compile(
    r"(?:ポイント|判断軸|判断基準|視点|カギ|鍵)(?:です|になります|となります|になるでしょう)。?$"
)
_GENERIC_OPENING_RE = re.compile(r"(?:選ぶ|選び|贈る|贈り物|際|場合|とき)")

# 前置きかもしれないが言い切れない語。当たったら何も飾らない
_UNSURE_RE = re.compile(r"(?:気にな|気がかり|気を配|迷|悩|不安|心配|おきたい|確かめたい|知りたい|でしょうか)")

# 段落の頭が Markdown のブロック記法だと、span で包むと意味が変わる
_BLOCK_START_RE = re.compile(r"^\s*(?:#+\s|[-*+>]\s|\d+\.\s|\||<|\{\{|```)")


def classify(paragraph: str) -> str:
    """'preamble' / 'unsure' / 'body' のどれかを返す。"""
    text = paragraph.strip()
    if _PREAMBLE_RE.search(text):
        return "preamble"
    if "本品" not in text and _CRITERIA_RE.search(text) and _GENERIC_OPENING_RE.search(text):
        return "preamble"
    if _UNSURE_RE.search(text):
        return "unsure"
    return "body"


def _wrappable(paragraph: object) -> bool:
    return (
        isinstance(paragraph, str)
        and bool(paragraph.strip())
        and "\n" not in paragraph.strip()
        and paragraph == paragraph.strip()
        and not _BLOCK_START_RE.search(paragraph)
    )


def narrative_point(value: object) -> tuple[int | None, int | None]:
    """(要点の段落番号, 前置きの段落番号) を返す。飾らないときは (None, None)。"""
    if not isinstance(value, list) or len(value) < 2:
        return None, None
    first, second = value[0], value[1]
    if not _wrappable(first):
        return None, None
    kind = classify(first)
    if kind == "body":
        return 0, None
    if kind == "preamble" and _wrappable(second) and classify(second) == "body":
        return 1, 0
    return None, None
