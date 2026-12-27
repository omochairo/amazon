"""出典のページが、その商品について書いているかを、商品名と型番だけで確かめる。

体験談の採掘 (mine_experience) で AGY が挙げる出典には、同じシリーズの別の商品や、商品名の
出てこないページが混ざる。ページの本文に次のどちらかがあれば「その商品のページ」とみなす。

- 型番か JAN (カタログのほかの商品名にほとんど出ないもの)
- 商品名の続いた文字列 (空白と記号は無視して 6 字以上、カタログのほかの商品名にほとんど出ないもの)

build_jules_prompt の citable_urls (記事の出典に使ってよいか) は語の単位で見るので、
「おこめくんとママのおにぎりやさん」のようなひらがなの名前や、「いすゞ ギガ ダンプカー」のような
短い語の並びを拾えない。ここは文字列で見る。

限界: 書いてある内容が正しいか、書き手が実際に使ったかは見ない。色違い・サイズ違いや、同じ名前で
型番だけ違う商品は同じ商品とみなす。
関連記事の欄に商品名があるだけのページも通る (本文だけを見る形も測ったが、正しいページを落とすほうが多かった)。
"""
from __future__ import annotations

import json
import logging
import pathlib
import re
import unicodedata

import source_pages

logger = logging.getLogger(__name__)

MIN_NAME_RUN = 6  # 商品名の続いた文字列として数える最小の長さ
MAX_CATALOG_HITS = 3  # カタログの商品名のうち、これを超える数に出る文字列では商品を特定しない

# 商品名に入っていても、その商品の名前ではない語。長さを数える前に取り除く
_SPEC_RE = re.compile(
    r"\d+(?:ピース|ピー|pcs|個|枚|点|本|歳|才|人|色|種類?|台|段|cm|mm|kg|ml|g|v)"
    r"|\d+|対象年齢|付き?|歳以上|以上|" + "|".join(
        sorted(map(re.escape, source_pages._STOP_TOKENS), key=len, reverse=True)))
_MIXED_CODE_RE = re.compile(r"(?=.*\d.*\d)[a-z][a-z0-9-]{3,}")  # TJB01・PGS-154。3way や 20cm は入らない
_JAN_RE = re.compile(r"4[59]\d{11}")
_WORD_RE = re.compile(r"[ァ-ヴー]{2,}|[一-龥々]{2,}|[ぁ-ん]{3,}|(?<![a-z0-9])[a-z]{3,}(?![a-z0-9])")  # 型番と一緒に出ていてほしい語


def _nfkc(text: str) -> str:
    return unicodedata.normalize("NFKC", text or "").lower()


def _squash(text: str) -> str:
    """空白と記号を除いた文字列。"""
    return re.sub(r"[\W_]+", "", _nfkc(text))


def _word_starts(text: str) -> list[int]:
    """_squash(text) の中で、語が始まる位置 (空白・記号の後か、文字の種類の変わり目)。

    語の途中から比べると「(スイートコ)レクション ミニ」のような断片が、
    カタログに無い珍しい文字列として通ってしまう。
    """
    starts, n = [], 0
    for word in re.finditer(r"[ァ-ヴー]+|[ぁ-んー]+|[一-龥々]+|[a-z]+|\d+|[^\W_]", text):
        starts.append(n)
        n += len(word.group())
    return starts


def load_catalog_titles(base: pathlib.Path) -> list[str]:
    """per_asin の全商品名 (NFKC・小文字)。約 2 万件を読むので、呼ぶのは 1 run に 1 回にする。"""
    titles = []
    for path in base.glob("*/amazon.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        item = data.get("item") if isinstance(data, dict) else None
        title = item.get("title") if isinstance(item, dict) else None
        if isinstance(title, str) and title:
            titles.append(_nfkc(title))
    if not titles:
        logger.warning("カタログの商品名を読めない (%s) — ありふれた語でも商品名とみなしてしまう", base)
    return titles


class Catalog:
    """カタログの商品名のうち、ある文字列・型番が出るものを数える。"""

    def __init__(self, titles: list[str]):
        self._titles = [_nfkc(t) for t in titles]
        self._squashed = [_squash(t) for t in titles]

    def is_common_run(self, run: str) -> bool:
        return self._over_limit(run in t for t in self._squashed)

    def is_common_code(self, pattern: re.Pattern) -> bool:
        return self._over_limit(pattern.search(t) for t in self._titles)

    @staticmethod
    def _over_limit(found) -> bool:
        n = 0
        for hit in found:
            n += bool(hit)
            if n > MAX_CATALOG_HITS:
                return True
        return False


def _code_pattern(code: str) -> re.Pattern:
    """型番の前後に英数字が続かないこと。ハイフンの有無は区別しない。"""
    body = "-?".join(re.escape(c) for c in code.replace("-", ""))
    return re.compile(rf"(?<![a-z0-9]){body}(?![a-z0-9])")


class ProductPageMatcher:
    """1 商品分の判定。matches(本文) が True なら、その商品のページとみなす。"""

    def __init__(self, title: str, catalog: Catalog, *, jan: str = "", brands: tuple[str, ...] = ()):
        self._catalog = catalog
        self._brands = sorted({b for b in map(_squash, brands) if b}, key=len, reverse=True)
        plain = _nfkc(title)
        # 「|」の後は説明文なので、名前としては使わない
        head = plain.split("|")[0]
        head = head if _squash(head) else plain
        self._name = _squash(head)
        self._starts = _word_starts(head)
        tokens = [t.lower() for t in source_pages.identity_tokens(unicodedata.normalize("NFKC", title or ""))]
        self._words = [w for w in _WORD_RE.findall(plain) if w not in source_pages._STOP_TOKENS]
        self._jans = {t for t in [str(jan or ""), *tokens] if _JAN_RE.fullmatch(t)}
        codes = {t for t in tokens
                 if t not in self._jans and (re.fullmatch(r"\d{5,8}", t) or _MIXED_CODE_RE.fullmatch(t))}
        self._codes = [p for c in sorted(codes) if not self._is_other_device(c, plain)
                       and not catalog.is_common_code(p := _code_pattern(c))]

    @staticmethod
    def _is_other_device(code: str, title: str) -> bool:
        """対応する相手の機種の型番か (「EK7000 対応」)。その機種のページは、この商品のページではない。"""
        return bool(re.search(_code_pattern(code).pattern + r"[^\s()\[\]【】]{0,15}\s?(?:対応|専用|互換)", title))

    def _has_code(self, text: str) -> bool:
        if any(jan in text for jan in self._jans):
            return True
        # 型番は無関係な番号と重なることがあるので、商品名の語も 1 つ求める
        return any(p.search(text) for p in self._codes) and any(w in text for w in self._words)

    def _has_name(self, text: str) -> bool:
        page, name = _squash(text), self._name
        for i in self._starts:
            j = i + MIN_NAME_RUN
            if j > len(name) or name[i:j] not in page:
                continue
            while j < len(name) and name[i:j + 1] in page:
                j += 1
            run = self._drop_partial_code(name, i, j, page)
            own = run
            for brand in self._brands:
                own = own.replace(brand, "")
            own = _SPEC_RE.sub("", own)
            if len(own) >= MIN_NAME_RUN and not (
                    self._catalog.is_common_run(run) or self._catalog.is_common_run(own)):
                return True
        return False

    @staticmethod
    def _drop_partial_code(name: str, i: int, j: int, page: str) -> str:
        """末尾が型番の途中で終わっていたら、その型番を除く (TJB01 と TJB12・TJB01DX は別の商品)。"""
        run = name[i:j]
        tail = re.search(r"[a-z0-9]+$", run)
        rest = re.match(r"[a-z0-9]*", name[j:]).group()
        if not tail or not re.search(r"\d", tail.group() + rest):
            return run
        if rest or not re.search(re.escape(run) + r"(?![a-z0-9])", page):
            return run[:tail.start()]
        return run

    def matches(self, text: str) -> bool:
        plain = _nfkc(text)
        return self._has_code(plain) or self._has_name(plain)
