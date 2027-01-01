"""generate_faq_seo.py

Issue #3332 N1 供給側「FAQ 実需要拡張 + meta_description 刷新」の生成スクリプト。

記事の FAQ を実需要クエリ (GSC 実クエリ・Google suggest・回答性監査の
missing_aspects) で拡張し、meta_description を実クエリを織り込んで刷新して
``data/articles/<slug>.seo.json`` sidecar に書く。消費側は既に実装済みで
(``scripts/build_post.py`` の ``_merge`` / ``SEO_KEYS``)、``faq_extended`` を
JSON-LD + 本文の FAQ セクションへ、``meta_description_optimized`` を meta タグへ
反映する。本スクリプトは sidecar を書くだけで build_post.py には触らない。

入力:
  - ``data/analytics/gsc_history/<年>-W<週>.json`` (最新週を自動選択。
    scripts.audit_query_entailment.find_latest_history_file と同じ規則)
  - ``data/analytics/answerability_audit.json`` (pages[].queries[].missing_aspects。
    不在でも動く)
  - ``data/raw/suggest/<ASIN>.json`` (実需要クエリ。不在でも動く)
  - ``data/articles/<stem>.json`` (記事本文。グラウンディング源)

対象選定 (優先度キュー):
  1. GSC で impressions があり CTR が低いページを優先 (imp 降順 x (1-ctr) 降順の
     スコア。scripts.detect_low_ctr_pages の閾値ロジックそのものは使わず、単純な
     スコアリングに留める)
  2. その後、未処理の記事を stem 順で埋める (全量 backfill)
  3. --force 無しなら sidecar に faq_extended と meta_description_optimized の
     両方が既にある記事はスキップ (冪等・日次で少しずつ backfill する設計)
  4. --limit (既定 30) 件で打ち切り

書き手 (--writer):
  - kilo (CLI の既定): Kilo が書き、gemma が読者役で感想を返し、Kilo が直す
    (scripts/faq_kilo_writer.py)。外部サービスなので GSC の検索語・回答性監査は渡さない。
    失敗した記事は gemma だけの作り方に戻す。続けて失敗したとき・時間を使い切ったときは
    残りの記事を全部 gemma で作る。
  - gemma: gemma4:26b-a4b-it-qat (Ollama /api/generate) へ記事 1 本につき 1 リクエスト。

記事本文には scripts.audit_query_entailment.build_judge_text をそのまま流用する
(再実装しない)。

グラウンディング制約 (owner 確定・agy/Web 検索は使わない):
  - 記事本文と商品データから回答できる質問のみを作る
  - 価格・最安値・在庫・ポイント・セール・割引など時間で変化する事実には
    一切言及しない (validate_faq/validate_meta_description が fail-closed で
    禁止語を弾く。既存 FAQ に価格の腐敗が混入していた実績があるため)

Issue: https://github.com/omochairo/amazon/issues/3332 (N1 設計コメント)
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import pathlib
import re
import time
from typing import Any

import requests

from scripts import age_semantics, faq_kilo_writer, official_howto
from scripts.faq_merge import (  # noqa: F401  動的事実の禁止語は build_post の faq_merge と共有する
    DYNAMIC_FACT_WORDS,
    contains_dynamic_fact as _contains_dynamic_fact,
)
from scripts._seo_sidecar import load_sidecar, sidecar_path, update_sidecar
from scripts.audit_query_entailment import (
    build_judge_text,
    discover_articles,
    extract_asin_from_page,
    find_latest_history_file,
)
from scripts.detect_low_ctr_pages import collect_top_queries_by_page

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("generate_faq_seo")

DEFAULT_ARTICLES_DIR = "data/articles"
DEFAULT_HISTORY_DIR = "data/analytics/gsc_history"
DEFAULT_SUGGEST_DIR = "data/raw/suggest"
DEFAULT_ANSWERABILITY = "data/analytics/answerability_audit.json"
DEFAULT_OLLAMA_URL = "http://localhost:11434"
# amazon-navi-brain#39 Step 0-c: #4528実測 (実プロンプト最大1,098 token、既定4096に
# 対し3.7倍の余裕) を踏まえた暫定値。ollamaは num_ctx 超過時に入力を無言で約半分に
# 切り詰める (#4528で実測済みの罠) ため、未設定のまま記事を厚くするのが最も危険。
# 8192 は K8 実測前の暫定値であり、決め切った値ではない。
DEFAULT_NUM_CTX = 8192
DEFAULT_MODEL = "gemma4:26b-a4b-it-qat"
DEFAULT_LIMIT = 30

GSC_QUERIES_PER_PAGE = 5
MAX_DEMAND_QUERIES = 15

REQUEST_TIMEOUT = 180
_MAX_EXTRA_RETRIES = 2  # 初回 + 2 リトライ = 最大 3 回試行
_RETRY_SLEEP_SECONDS = 2.0

# Kilo を使う時間の上限。26-faq-seo-lane は job timeout 45 分で、内部リンク作り (約 2 分) が後に続く。
# 1 本 約 50 秒 (2026-12-26) 〜 約 3 分 (12-27。1 回の返事が 41〜81 秒) と日で変わる。
# これを過ぎたら残りの記事は gemma (1 本 約 20 秒) で作る。
# 期限の直前に始めた 1 本が最悪まで延びても、15 分 + 約 15 分 (Kilo に 2 度聞く x 約 365 秒
# [60 秒以内の失敗 + 5 秒 + 最長 300 秒] + gemma の感想 180 秒) + 残り 14 本 x 20 秒 = 約 35 分。
KILO_BUDGET_SECONDS = 900.0
KILO_MAX_CONSECUTIVE_FAILURES = 2

# --------------------------------------------------------------------------
# validator の閾値 (動的事実 = 時間で変化する事実の禁止語)
# --------------------------------------------------------------------------
MIN_QUESTION_LEN = 5
MAX_QUESTION_LEN = 100
MIN_ANSWER_LEN = 20
MAX_ANSWER_LEN = 400
MAX_FAQ_ITEMS = 6

MIN_META_LEN = 60
MAX_META_LEN = 140

GENERATION_PROMPT_TEMPLATE = """あなたは記事の FAQ を実需要クエリで拡張し、meta_description を刷新するアシスタントです。

# 記事本文
{article_text}

# 実需要クエリ (検索ユーザーが実際に検索している/知りたいこと)
{demand_queries}

# 既存 FAQ
{existing_faq}

## 指示
- 記事本文と商品データから回答できる質問のみを作ってください。答えが本文に無い質問は作らないでください。
- 価格・金額・最安値・在庫・ポイント還元・セール・割引など時間で変化する事実には一切言及しないでください (「楕円形」のような形状の説明や「着目ポイント」のような要点の記述は問題ありません)。
- FAQ は最大6問。既存FAQのうち有用なものは残してよいですが、動的事実に触れているものは必ず捨ててください。
- meta_descriptionは80〜120字の日本語で、検索クエリを自然に織り込んでください。

次の JSON スキーマだけを出力してください (他の説明文は一切含めない):
{{"faq": [{{"question": "...", "answer": "..."}}], "meta_description": "..."}}
"""


class GenerationError(Exception):
    """gemma 生成呼び出しがリトライ上限まで失敗した。"""


# --------------------------------------------------------------------------
# validator (pure function)
# --------------------------------------------------------------------------

def validate_faq(faq: Any, *, max_items: int = MAX_FAQ_ITEMS) -> list[dict[str, str]]:
    """gemma が生成した FAQ 候補を検証し、有効な Q&A だけを返す (fail-closed)。

    1 件の drop が他の Q&A の判定を妨げない。同一 question は先勝ちで重複除去し、
    最終的に ``max_items`` 件を超えたら先頭から切り詰める。
    """
    if not isinstance(faq, list):
        return []

    kept: list[dict[str, str]] = []
    seen_questions: set[str] = set()
    for item in faq:
        if not isinstance(item, dict):
            continue
        question = item.get("question")
        answer = item.get("answer")
        if not isinstance(question, str) or not isinstance(answer, str):
            continue
        question = question.strip()
        answer = answer.strip()
        if not question or not answer:
            continue
        if len(question) < MIN_QUESTION_LEN or len(question) > MAX_QUESTION_LEN:
            continue
        if len(answer) < MIN_ANSWER_LEN or len(answer) > MAX_ANSWER_LEN:
            continue
        if _contains_dynamic_fact(question) or _contains_dynamic_fact(answer):
            continue
        if question in seen_questions:
            continue
        seen_questions.add(question)
        kept.append({"question": question, "answer": answer})

    return kept[:max_items]


def drop_age_conflicts(faq: list[dict[str, str]], age_months: int | None) -> list[dict[str, str]]:
    """記事の対象年齢と違う年齢を答えた Q&A を落とす (navi-brain#305)。"""
    return [q for q in faq if not age_semantics.faq_age_conflicts([q], age_months)]


def validate_meta_description(text: Any) -> str | None:
    """gemma が生成した meta_description を検証する。不採用なら None を返す。

    生成指示は 80〜120 字だが、validator は 60〜140 字まで許容幅を持たせる。
    """
    if not isinstance(text, str):
        return None
    if "\n" in text or "\r" in text:
        return None
    stripped = text.strip()
    if len(stripped) < MIN_META_LEN or len(stripped) > MAX_META_LEN:
        return None
    if _contains_dynamic_fact(stripped):
        return None
    return stripped


# --------------------------------------------------------------------------
# 対象選定 (優先度キュー)
# --------------------------------------------------------------------------

def build_asin_page_map(by_page: list[dict[str, Any]]) -> dict[str, str]:
    """GSC by_page の各行から asin -> page URL のマップを作る (先勝ち)。"""
    out: dict[str, str] = {}
    for row in by_page or []:
        page = row.get("page")
        if not page:
            continue
        asin = extract_asin_from_page(page)
        if asin and asin not in out:
            out[asin] = page
    return out


def build_priority_queue(article_index: dict[str, pathlib.Path], by_page: list[dict[str, Any]]) -> list[str]:
    """asin を優先度順 (GSC 高 imp x 低 CTR 優先 → 未処理 backfill) に並べる。

    スコア = impressions * (1 - ctr) (impressions 降順 x ctr 昇順に相当)。
    同点は asin 昇順で決定的に tie-break する。GSC に出てこない残りの記事は
    stem 昇順で末尾に追加する (全量 backfill)。
    """
    scored: list[tuple[float, str]] = []
    seen: set[str] = set()
    for row in by_page or []:
        page = row.get("page")
        impressions = row.get("impressions", 0) or 0
        ctr = row.get("ctr", 0.0) or 0.0
        if not page or impressions <= 0:
            continue
        asin = extract_asin_from_page(page)
        if not asin or asin not in article_index or asin in seen:
            continue
        score = impressions * (1.0 - ctr)
        scored.append((score, asin))
        seen.add(asin)

    scored.sort(key=lambda t: (-t[0], t[1]))
    ordered = [asin for _, asin in scored]

    remaining = sorted(
        (asin for asin in article_index if asin not in seen),
        key=lambda a: article_index[a].stem,
    )
    ordered.extend(remaining)
    return ordered


def select_targets(
    article_index: dict[str, pathlib.Path],
    by_page: list[dict[str, Any]],
    articles_dir: pathlib.Path,
    *,
    force: bool = False,
    limit: int = DEFAULT_LIMIT,
) -> list[tuple[str, pathlib.Path, pathlib.Path]]:
    """優先度順に並べ、skip 判定・limit を適用した処理対象リストを返す。

    戻り値は ``(asin, article_path, sidecar_path)`` のリスト。
    """
    ordered = build_priority_queue(article_index, by_page)
    targets: list[tuple[str, pathlib.Path, pathlib.Path]] = []
    for asin in ordered:
        article_path = article_index[asin]
        sc_path = sidecar_path(articles_dir, article_path.stem)
        if not force:
            existing = load_sidecar(sc_path)
            if existing.get("faq_extended") and existing.get("meta_description_optimized"):
                continue
        targets.append((asin, article_path, sc_path))
        if len(targets) >= limit:
            break
    return targets


# --------------------------------------------------------------------------
# 実需要クエリの収集
# --------------------------------------------------------------------------

def load_suggest_queries(suggest_dir: pathlib.Path, asin: str) -> list[str]:
    """data/raw/suggest/<ASIN>.json から suggestions[].query の一覧を読む。"""
    path = suggest_dir / f"{asin}.json"
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(data, dict):
        return []
    out: list[str] = []
    for s in data.get("suggestions") or []:
        if isinstance(s, dict):
            q = s.get("query")
            if isinstance(q, str) and q.strip():
                out.append(q.strip())
    return out


def load_answerability_missing_aspects(answerability_path: pathlib.Path) -> dict[str, list[str]]:
    """answerability_audit.json から asin -> missing_aspects (フラット化) を作る。"""
    if not answerability_path.exists():
        return {}
    try:
        data = json.loads(answerability_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(data, dict):
        return {}

    out: dict[str, list[str]] = {}
    for page in data.get("pages") or []:
        if not isinstance(page, dict):
            continue
        asin = page.get("asin")
        if not isinstance(asin, str) or not asin:
            continue
        aspects: list[str] = []
        for q in page.get("queries") or []:
            if not isinstance(q, dict):
                continue
            for m in q.get("missing_aspects") or []:
                if isinstance(m, str) and m.strip():
                    aspects.append(m.strip())
        if aspects:
            out.setdefault(asin, []).extend(aspects)
    return out


def merge_demand_queries(
    suggest_queries: list[str],
    gsc_queries: list[str],
    missing_aspects: list[str],
    *,
    limit: int = MAX_DEMAND_QUERIES,
) -> list[str]:
    """suggest + GSC 上位クエリ + missing_aspects をマージし、重複除去 + 上限で切り詰める。"""
    merged: list[str] = []
    seen: set[str] = set()
    for q in list(suggest_queries) + list(gsc_queries) + list(missing_aspects):
        if not isinstance(q, str):
            continue
        q = q.strip()
        if q and q not in seen:
            seen.add(q)
            merged.append(q)
    return merged[:limit]


# --------------------------------------------------------------------------
# gemma 呼び出し
# --------------------------------------------------------------------------

def build_generation_prompt(
    article_text: str, demand_queries: list[str], existing_faq: list[dict[str, Any]],
) -> str:
    """FAQ 生成の指示文を組み立てる (gemma・Kilo 共通)。"""
    demand_text = "\n".join(f"- {q}" for q in demand_queries) if demand_queries else "(なし)"
    existing_lines = [
        f"Q: {item.get('question')}\nA: {item.get('answer')}"
        for item in existing_faq
        if isinstance(item, dict) and isinstance(item.get("question"), str) and isinstance(item.get("answer"), str)
    ]
    existing_text = "\n".join(existing_lines) if existing_lines else "(なし)"
    return GENERATION_PROMPT_TEMPLATE.format(
        article_text=article_text, demand_queries=demand_text, existing_faq=existing_text,
    )


def ask_gemma_json(
    prompt: str,
    ollama_url: str,
    model: str,
    session: requests.Session,
    sleeper=time.sleep,
    num_ctx: int = DEFAULT_NUM_CTX,
    extra_retries: int = _MAX_EXTRA_RETRIES,
) -> dict[str, Any]:
    """gemma (`/api/generate`) に聞いて JSON オブジェクトを返す。

    HTTP エラー / 接続エラー / JSON パース失敗は最大 ``extra_retries`` 回まで
    再試行し、それでも失敗したら GenerationError を送出する。
    """
    url = f"{ollama_url.rstrip('/')}/api/generate"
    body = {
        "model": model,
        "prompt": prompt,
        "stream": False,
        "think": False,
        "format": "json",
        "keep_alive": "30m",
        "options": {"temperature": 0, "num_ctx": num_ctx},
    }

    last_err: Exception | None = None
    attempts = extra_retries + 1
    for attempt in range(1, attempts + 1):
        try:
            resp = session.post(url, json=body, timeout=REQUEST_TIMEOUT)
            resp.raise_for_status()
            payload = resp.json()
            raw = payload.get("response") if isinstance(payload, dict) else None
            if not isinstance(raw, str) or not raw.strip():
                raise GenerationError("empty /api/generate response")
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                raise GenerationError("generation response is not a JSON object")
            return parsed
        except (requests.RequestException, GenerationError, ValueError) as e:
            last_err = e
            if attempt < attempts:
                logger.warning("generation call failed (attempt %d/%d): %s", attempt, attempts, e)
                sleeper(_RETRY_SLEEP_SECONDS)
            else:
                logger.error("generation call failed after %d attempt(s): %s", attempts, e)
    raise GenerationError(str(last_err))


def call_gemma_faq_seo(
    article_text: str,
    demand_queries: list[str],
    existing_faq: list[dict[str, Any]],
    ollama_url: str,
    model: str,
    session: requests.Session,
    sleeper=time.sleep,
    num_ctx: int = DEFAULT_NUM_CTX,
) -> dict[str, Any]:
    """gemma に FAQ 拡張 + meta_description 刷新を問い合わせる。

    失敗したら例外を送出せず、``error`` フィールド付きの dict を返す
    (1 記事の失敗で他記事の処理を止めない)。
    """
    prompt = build_generation_prompt(article_text, demand_queries, existing_faq)
    try:
        parsed = ask_gemma_json(prompt, ollama_url, model, session, sleeper, num_ctx)
    except GenerationError as e:
        return {"faq": [], "meta_description": None, "error": str(e)}
    return {
        "faq": parsed.get("faq") if isinstance(parsed.get("faq"), list) else [],
        "meta_description": parsed.get("meta_description"),
        "error": None,
    }


def call_kilo_faq_seo(
    asin: str,
    article_text: str,
    public_queries: list[str],
    existing_faq: list[dict[str, Any]],
    ollama_url: str,
    model: str,
    session: requests.Session,
    kilo_session: requests.Session,
    sleeper=time.sleep,
    num_ctx: int = DEFAULT_NUM_CTX,
    age_months: int | None = None,
) -> dict[str, Any]:
    """Kilo が書き、gemma が読者役になる作り方。使える案が無ければ KiloError。

    ``public_queries`` には公開の検索候補だけを渡すこと (GSC の検索語を外に出さない)。
    """
    base = build_generation_prompt(article_text, public_queries, existing_faq)
    # 既存 FAQ は build_judge_text が文字数の上限で切ることがあるので、別に足す
    source = "\n".join([article_text, *public_queries] + [
        str(item.get(key) or "") for item in existing_faq if isinstance(item, dict) for key in ("question", "answer")
    ])

    def accept(parsed: dict[str, Any]) -> dict[str, Any] | None:
        raw = parsed.get("faq")
        if not isinstance(raw, list):
            return None
        # 落とした分を後ろの問いで補えるよう、6 問で切るのは最後
        faq = faq_kilo_writer.clean_faq(validate_faq(raw, max_items=len(raw)), source)
        faq, _ = official_howto.filter_howto_faq(faq, official_howto.load(asin))
        faq = drop_age_conflicts(faq, age_months)[:MAX_FAQ_ITEMS]
        if len(faq) < faq_kilo_writer.MIN_FAQ_ITEMS:
            return None
        meta = validate_meta_description(parsed.get("meta_description"))
        if meta and not faq_kilo_writer.is_clean_text(meta, source):
            meta = None
        return {"faq": faq, "meta_description": meta, "dropped": max(0, len(raw) - len(faq))}

    result = faq_kilo_writer.write_with_reader(
        base, article_text, public_queries,
        ask=lambda p: faq_kilo_writer.ask_kilo(p, kilo_session, sleeper),
        # 感想は無くても最初の案で続けられるので、やり直さない
        review=lambda p: ask_gemma_json(p, ollama_url, model, session, sleeper, num_ctx, extra_retries=0),
        accept=accept,
    )
    return {**result, "error": None}


# --------------------------------------------------------------------------
# 実行本体
# --------------------------------------------------------------------------

def run(
    articles_dir: pathlib.Path,
    *,
    history_dir: pathlib.Path,
    history_file: pathlib.Path | None = None,
    suggest_dir: pathlib.Path,
    answerability_path: pathlib.Path,
    ollama_url: str = DEFAULT_OLLAMA_URL,
    model: str = DEFAULT_MODEL,
    limit: int = DEFAULT_LIMIT,
    force: bool = False,
    dry_run: bool = False,
    session: requests.Session | None = None,
    sleeper=time.sleep,
    num_ctx: int = DEFAULT_NUM_CTX,
    writer: str = "gemma",
    kilo_session: requests.Session | None = None,
    clock=time.monotonic,
) -> dict[str, Any]:
    """全記事を走査し、対象を選定して sidecar を書く (テスト・main 双方から呼べるように分離)。"""
    summary: dict[str, Any] = {
        "processed": 0, "faq_written": 0, "meta_written": 0, "faq_dropped": 0, "errors": 0,
        "writers": {},
    }

    article_index = discover_articles(articles_dir)
    if not article_index:
        logger.info("no articles found under %s", articles_dir)
        return summary

    src = history_file or find_latest_history_file(history_dir)
    gsc: dict[str, Any] = {}
    if src is not None and src.exists():
        try:
            gsc = json.loads(src.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            logger.warning("failed to read gsc history %s: %s; proceeding backfill-only", src, e)
    else:
        logger.info("no gsc_history file found under %s; proceeding backfill-only", history_dir)

    by_page = gsc.get("by_page") or []
    queries_by_page = collect_top_queries_by_page(gsc.get("by_combo") or [], GSC_QUERIES_PER_PAGE)
    asin_to_page = build_asin_page_map(by_page)
    missing_by_asin = load_answerability_missing_aspects(answerability_path)

    targets = select_targets(article_index, by_page, articles_dir, force=force, limit=limit)
    if not targets:
        logger.info("no target articles to process (all up to date, or none discovered)")
        return summary

    session = session or requests.Session()
    use_kilo = writer == "kilo"
    kilo_session = kilo_session or (requests.Session() if use_kilo else None)
    kilo_deadline = clock() + KILO_BUDGET_SECONDS
    kilo_failures = 0  # 続けて失敗した数
    dry_run_results: list[dict[str, Any]] = []

    for asin, article_path, sc_path in targets:
        try:
            article = json.loads(article_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            logger.warning("skip %s: failed to read/parse: %s", article_path, e)
            summary["processed"] += 1
            summary["errors"] += 1
            continue

        article_text = build_judge_text(article)
        age_months = age_semantics.age_min_months_from_article(article)
        suggest_queries = load_suggest_queries(suggest_dir, asin)
        gsc_queries = [q.get("query", "") for q in queries_by_page.get(asin_to_page.get(asin, ""), [])]
        missing_aspects = missing_by_asin.get(asin, [])
        demand_queries = merge_demand_queries(suggest_queries, gsc_queries, missing_aspects)
        existing_faq = article.get("faq") if isinstance(article.get("faq"), list) else []

        if use_kilo and clock() > kilo_deadline:
            logger.warning("kilo time budget used up; the rest goes to gemma")
            use_kilo = False
        result = None
        if use_kilo:
            try:
                result = call_kilo_faq_seo(
                    asin, article_text, merge_demand_queries(suggest_queries, [], []), existing_faq,
                    ollama_url, model, session, kilo_session, sleeper, num_ctx, age_months,
                )
                kilo_failures = 0
            except Exception as e:  # noqa: BLE001  外部サービスの都合で FAQ 作りを止めない
                kilo_failures += 1
                logger.warning("kilo failed for %s, falling back to gemma: %s", article_path.stem, e)
                if kilo_failures >= KILO_MAX_CONSECUTIVE_FAILURES:
                    logger.warning("kilo failed %d times in a row; the rest goes to gemma", kilo_failures)
                    use_kilo = False
        if result is None:
            result = call_gemma_faq_seo(article_text, demand_queries, existing_faq, ollama_url, model, session, sleeper, num_ctx)
        summary["processed"] += 1

        if result.get("error"):
            summary["errors"] += 1
            logger.error("generation failed for %s: %s", article_path.stem, result["error"])
            continue

        raw_faq = result.get("faq") or []
        validated_faq = validate_faq(raw_faq)
        # #7957 (#7955 A-4): 公式の手順 (reviewed steps) が無いページでは、
        # 遊び方・使い方を問う FAQ を作らない。build_post もビルド時に同じ条件で落とす。
        validated_faq, _ = official_howto.filter_howto_faq(validated_faq, official_howto.load(asin))
        # 記事の対象年齢と違う年齢を答えた Q&A は捨てる (navi-brain#305)
        validated_faq = drop_age_conflicts(validated_faq, age_months)
        summary["faq_dropped"] += max(0, len(raw_faq) - len(validated_faq)) + result.get("dropped", 0)
        used_writer = result.get("writer", "gemma")
        summary["writers"][used_writer] = summary["writers"].get(used_writer, 0) + 1
        validated_meta = validate_meta_description(result.get("meta_description"))

        updates: dict[str, Any] = {}
        if validated_faq:
            updates["faq_extended"] = validated_faq
            # 後で書き手ごとに効果を比べるための印。build_post は読まない (SEO_KEYS に無い)
            updates["faq_writer"] = used_writer
            summary["faq_written"] += 1
        if validated_meta:
            updates["meta_description_optimized"] = validated_meta
            summary["meta_written"] += 1

        if dry_run:
            entry = {"asin": asin, "stem": article_path.stem}
            entry.update(updates)
            dry_run_results.append(entry)
            continue

        if updates:
            update_sidecar(sc_path, updates)

    logger.info(
        "done: processed=%d faq_written=%d meta_written=%d faq_dropped=%d errors=%d",
        summary["processed"], summary["faq_written"], summary["meta_written"],
        summary["faq_dropped"], summary["errors"],
    )
    if writer == "kilo" and summary["processed"] and not any(w.startswith("kilo") for w in summary["writers"]):
        # gemma に戻って緑で終わるので、Kilo が使えていないことを見えるようにする
        print("::warning::Kilo が 1 本も書けず、全部 gemma で作りました")
    print(json.dumps(summary, ensure_ascii=False))
    if dry_run:
        print(json.dumps(dry_run_results, ensure_ascii=False, indent=2))
    return summary


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--articles-dir", default=DEFAULT_ARTICLES_DIR, help="記事 JSON のディレクトリ")
    ap.add_argument("--history-dir", default=DEFAULT_HISTORY_DIR, help="GSC 週次履歴のディレクトリ")
    ap.add_argument("--history-file", default=None, help="明示的な履歴ファイルパス (未指定なら最新週を自動選択)")
    ap.add_argument("--suggest-dir", default=DEFAULT_SUGGEST_DIR, help="Google suggest 実需要クエリのディレクトリ")
    ap.add_argument("--answerability", default=DEFAULT_ANSWERABILITY, help="回答性監査 JSON のパス")
    ap.add_argument("--ollama-url", default=os.environ.get("OLLAMA_URL", DEFAULT_OLLAMA_URL))
    ap.add_argument("--model", default=os.environ.get("SEO_GEN_MODEL", DEFAULT_MODEL))
    ap.add_argument("--limit", type=int, default=DEFAULT_LIMIT, help="1 回の実行で処理する記事数の上限")
    ap.add_argument("--force", action="store_true", help="既に faq_extended/meta_description_optimized がある記事も再生成する")
    ap.add_argument("--dry-run", action="store_true", help="sidecar を書かず、生成結果を stdout に出す")
    ap.add_argument("--num-ctx", type=int,
                     default=int(os.environ.get("OLLAMA_NUM_CTX", DEFAULT_NUM_CTX)),
                     help="amazon-navi-brain#39 Step 0-c: ollama num_ctx (未設定時は超過分を無言で切り詰める罠がある)")
    ap.add_argument("--writer", choices=("kilo", "gemma"), default=os.environ.get("FAQ_WRITER") or "kilo",
                    help="FAQ の書き手。kilo は失敗した記事を gemma で作る")
    args = ap.parse_args()

    run(
        articles_dir=pathlib.Path(args.articles_dir),
        history_dir=pathlib.Path(args.history_dir),
        history_file=pathlib.Path(args.history_file) if args.history_file else None,
        suggest_dir=pathlib.Path(args.suggest_dir),
        answerability_path=pathlib.Path(args.answerability),
        ollama_url=args.ollama_url,
        model=args.model,
        limit=args.limit,
        force=args.force,
        dry_run=args.dry_run,
        num_ctx=args.num_ctx,
        writer=args.writer,
    )
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
