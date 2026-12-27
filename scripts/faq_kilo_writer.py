"""Kilo が FAQ を書き、手元の gemma が読者役で感想を返し、Kilo が直す (generate_faq_seo の書き手)。

経緯 (2026-12-26 の比較、8 記事 x 7 通り・書き手を伏せて採点): gemma だけより、この形のほうが
記事本文の具体的な話を拾い、本文に無いことも足さなかった。Kilo が使えないときは
generate_faq_seo が今までの gemma だけの作り方に戻す。

Kilo は外部の無料サービスで、送った内容を相手が保存しうる。だから渡してよいのは公開済みの
もの (記事本文・既存 FAQ・Google suggest) だけ。**GSC の検索語と回答性監査の結果は渡さない。**
gemma の感想も Kilo に渡るので、感想を作る側にも同じ公開の材料しか見せない。

呼ぶたびに中のモデルが変わるため、出力は ``clean_faq`` / ``is_clean_text`` で必ず検査する。
"""
from __future__ import annotations

import json
import logging
import re
import time
import unicodedata
from typing import Any, Callable

import requests

logger = logging.getLogger("faq_kilo_writer")

# 鍵は要らない (無料モデルは匿名で呼べる。IP ごとに 1 時間 200 回)。
# https://kilo.ai/docs/gateway/authentication#anonymous-access
KILO_URL = "https://api.kilo.ai/api/gateway/chat/completions"
KILO_MODEL = "kilo-auto/free"
KILO_CALL_SECONDS = 150.0  # 1 回の呼び出しの上限 (接続から本文を読み終わるまで)
KILO_ATTEMPTS = 2
KILO_RETRY_SLEEP = 5.0
# これより長くかかって失敗したら聞き直さない (相手が遅い日に待ちが 2 倍になるだけ)
KILO_RETRY_WITHIN_SECONDS = 60.0
KILO_MAX_TOKENS = 8000  # 考える分を含む。少ないと本文が空で返る
KILO_MAX_BYTES = 1_000_000

# 検査で減った結果がこれ未満なら、その案は使わない
MIN_FAQ_ITEMS = 3
MAX_REVIEW_ITEMS = 8
MAX_REVIEW_CHARS = 3000

EXTRA_RULES = """
追加の指示:
- 取扱説明書の注意の写しや、どの商品にも当てはまる一般論は書かないでください。注意は、この商品ならではで、買うかどうかの判断が変わるものだけにし、「注意点は？」という質問は作らないでください。
- 本文にある具体的な話 (遊ぶ場面・似た商品との違い・大きさや中身) を優先してください。
- 自然な日本語だけで書いてください。本文に無い英単語や数字を入れないでください。
"""

REVIEW_PROMPT_TEMPLATE = """あなたは、おもちゃを探してこの記事に来た親です。買うかどうか迷っています。編集者ではなく読者として、下の FAQ を読んで感想を返してください。

# 記事本文
{article_text}

# 読者が検索している言葉
{demand_queries}

# FAQ
{faq}

## 見るところ
- 自分が本当に知りたいことに、最初の一文で答えているか
- この商品ならではの具体的な話か（どの商品にも当てはまる一般論・注意書きの写し・宣伝文句はつまらない）
- 遊ぶ場面が浮かび、欲しくなるか
- 記事本文に書いていないことを言っていないか
- 本文にもっと面白い・役に立つ話があるのに、使われていないものは無いか
本文に無い情報を足せとは言わないでください。良いものは直さなくてよいです。

次の JSON だけを返してください:
{{"comments": [{{"question": "対象の質問（新しく欲しい質問ならその案）", "verdict": "keep か fix か drop か add", "reason": "どこをどう直してほしいか。本文のどの話を使うか"}}]}}
"""

REVISE_PROMPT_SUFFIX = """

# あなたが前に作った FAQ
{faq}

# 読者の感想
{comments}

上の指示を守ったまま、読者の感想を踏まえて FAQ を直してください。感想が本文と食い違うとき・本文に無いことを求めているときは従わないでください。keep のものは変えないでください。meta_description も含めて、同じ JSON スキーマだけを出力してください。
"""


class KiloError(Exception):
    """Kilo が使える答えを返さなかった。"""


# --------------------------------------------------------------------------
# 出力の検査
# --------------------------------------------------------------------------

_LATIN_RE = re.compile(r"[a-z]{3,}")
_NUMBER_RE = re.compile(r"\d+(?:\.\d+)?")
_KANJI_COUNT_RE = re.compile(r"(?<![一二三四五六七八九十百千])([一二三四五六七八九])(?=[人つ個種台本枚色回歳才])")
_MARKUP_RE = re.compile(r"https?://|www\.|[<>`{}\\]")
_OK_SYMBOLS = frozenset("～－–—㎝㎜髙")  # JIS の表に無いが、日本語の文でふつうに使う記号
_WARNING_QUESTION_RE = re.compile(r"注意(?:点|事項|すべき|する|は)|気をつけ")


def _norm(text: str) -> str:
    return unicodedata.normalize("NFKC", text).lower()


def _numbers(text: str) -> set[str]:
    """数字の集合。桁区切りのカンマは外し、「二人」「三つ」は 2・3 とみなす。"""
    t = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", _norm(text))
    kanji = {str("一二三四五六七八九".index(k) + 1) for k in _KANJI_COUNT_RE.findall(t)}
    return set(_NUMBER_RE.findall(t)) | kanji


def _is_japanese_char(ch: str) -> bool:
    """JIS の文字集合にあるか。簡体字・ハングルなどの混入を見つける。"""
    if ch in _OK_SYMBOLS:
        return True
    try:
        ch.encode("euc_jis_2004")
    except UnicodeEncodeError:
        return False
    return not ("\u0370" <= ch <= "\u052f")  # ギリシャ文字・キリル文字は JIS にもある


def is_clean_text(text: str, source: str) -> bool:
    """``source`` (記事本文など) に無い英単語・数字・外国の文字・URL やタグが混じっていないか。"""
    t, src = _norm(text), _norm(source)
    if _MARKUP_RE.search(t):
        return False
    if set(_LATIN_RE.findall(t)) - set(_LATIN_RE.findall(src)):
        return False
    if _numbers(text) - _numbers(source) - {"1"}:  # 「1 つ」「1 人」は数え方なので見ない
        return False
    return all(_is_japanese_char(ch) for ch in set(text) - set(source))


def clean_faq(faq: list[dict[str, str]], source: str) -> list[dict[str, str]]:
    """validate_faq を通った Q&A から、崩れたものと注意書きを問いにしたものを落とす。"""
    return [
        item for item in faq
        if not _WARNING_QUESTION_RE.search(item["question"])
        and is_clean_text(item["question"] + "\n" + item["answer"], source)
    ]


# --------------------------------------------------------------------------
# Kilo の呼び出し
# --------------------------------------------------------------------------

def parse_json_object(text: str) -> dict[str, Any]:
    """前後に説明文や ``` が付いていても、中の JSON オブジェクトを取り出す。"""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise KiloError("no JSON object in the response")
    data = json.loads(text[start:end + 1])
    if not isinstance(data, dict):
        raise KiloError("response is not a JSON object")
    return data


def _post_once(prompt: str, session: requests.Session, clock: Callable[[], float]) -> str:
    """1 回だけ問い合わせて本文を返す。

    相手は書き終わってから全部を一度に返すので、最初の 1 バイトまでの待ちが書く時間そのものになる
    (2026-12-27 の実測で 6 本 41〜81 秒。60 秒で切っていた日は 1 本も書けなかった)。
    requests の timeout は「次の 1 バイトまで」の長さで、相手が空白を送り続けると切れないので、
    読みながら自分でも時間を数える。
    """
    deadline = clock() + KILO_CALL_SECONDS
    body = {
        "model": KILO_MODEL,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": KILO_MAX_TOKENS,
    }
    with session.post(KILO_URL, json=body, timeout=(10, KILO_CALL_SECONDS), stream=True) as resp:
        resp.raise_for_status()
        chunks: list[bytes] = []
        size = 0
        for chunk in resp.iter_content(chunk_size=8192):
            chunks.append(chunk)
            size += len(chunk)
            if size > KILO_MAX_BYTES:
                raise KiloError("response too large")
            if clock() > deadline:
                raise KiloError("timed out")
    payload = json.loads(b"".join(chunks).decode("utf-8"))
    try:
        choice = payload["choices"][0]
        content = choice["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise KiloError("unexpected response shape") from None
    if choice.get("finish_reason") not in (None, "stop"):
        raise KiloError(f"incomplete response (finish_reason={choice.get('finish_reason')})")
    if not isinstance(content, str) or not content.strip():
        raise KiloError("empty response")
    return content


def ask_kilo(
    prompt: str,
    session: requests.Session,
    sleeper: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Kilo に聞いて JSON オブジェクトを返す。``KILO_ATTEMPTS`` 回とも駄目なら KiloError。"""
    last: Exception | None = None
    for attempt in range(1, KILO_ATTEMPTS + 1):
        started = clock()
        try:
            return parse_json_object(_post_once(prompt, session, clock))
        except (requests.RequestException, KiloError, ValueError) as e:
            last = e
            status = getattr(getattr(e, "response", None), "status_code", None)
            if status is not None and 400 <= status < 500:
                break  # 上限 (429) や受付拒否は、すぐ聞き直しても同じ
            logger.warning("kilo call failed (attempt %d/%d): %s", attempt, KILO_ATTEMPTS, e)
            if clock() - started > KILO_RETRY_WITHIN_SECONDS:
                break
            if attempt < KILO_ATTEMPTS:
                sleeper(KILO_RETRY_SLEEP)
    raise KiloError(str(last))


# --------------------------------------------------------------------------
# 書く → 読者の感想 → 直す
# --------------------------------------------------------------------------

def write_with_reader(
    base_prompt: str,
    article_text: str,
    public_queries: list[str],
    *,
    ask: Callable[[str], dict[str, Any]],
    review: Callable[[str], dict[str, Any]],
    accept: Callable[[dict[str, Any]], dict[str, Any] | None],
) -> dict[str, Any]:
    """FAQ を作って返す。使える案が無ければ KiloError。

    ``ask`` は Kilo、``review`` は gemma。``accept`` は検査で、使えない案なら None を返す。
    感想か直しの段で失敗しても、最初の案が使えるならそれを返す。
    """
    prompt = base_prompt + EXTRA_RULES
    raw_draft = ask(prompt)
    if not isinstance(raw_draft.get("faq"), list) or not raw_draft["faq"]:
        raise KiloError("no FAQ in the draft")
    draft = accept(raw_draft)

    revised = None
    # 検査で落ちたものも、直せば使えるので読者に見せる。長すぎる案は切る (gemma は入り切らない分を黙って捨てる)
    faq_text = json.dumps(raw_draft["faq"][:MAX_REVIEW_ITEMS], ensure_ascii=False)[:MAX_REVIEW_CHARS]
    try:
        comments = review(REVIEW_PROMPT_TEMPLATE.format(
            article_text=article_text,
            demand_queries="\n".join(f"- {q}" for q in public_queries) or "(なし)",
            faq=faq_text,
        )).get("comments")
        if not isinstance(comments, list) or not comments:
            raise KiloError("the reader returned no comments")
        revised = accept(ask(prompt + REVISE_PROMPT_SUFFIX.format(
            faq=faq_text, comments=json.dumps(comments, ensure_ascii=False),
        )))
    except Exception as e:  # noqa: BLE001  感想と直しは「足し」なので、失敗は最初の案で続ける
        logger.warning("reader/revise step failed, keeping the draft: %s", e)

    if revised:
        if not revised.get("meta_description") and draft:
            revised["meta_description"] = draft.get("meta_description")
        return {**revised, "writer": "kilo+reader"}
    if draft:
        return {**draft, "writer": "kilo"}
    raise KiloError("no usable FAQ after validation")
