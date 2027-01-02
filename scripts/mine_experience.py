"""mine_experience.py

Issue #3203 Phase 2: 体験談供給レーン。K8 LLM ワーカー上で実行され、
Web 横断 (Antigravity CLI / agy) / third-party 本文 / Threads / YouTube (opportunistic) /
Yahoo レビュー低速蓄積 (crawl_yahoo_reviews.py の出力) から体験談 snippet を抽出し、
data/raw/per_asin/<ASIN>/experience.json に書き出す read-mostly スクリプト。

設計: docs/article-quality-overhaul-design.md §5 (Phase 2)

対象 ASIN 選定 (select_targets, #4841: 未採掘優先):
  ① answerability_audit.json / rewrite_queue/*.json 由来で experience.json が無い ASIN
  ② 同じ由来で再採掘が必要な ASIN (generated_at が --remine-after-days より古い、
     または記事が generated_at より後に更新されている)
  ③ 記事はあるが experience.json が無い ASIN (未採掘の残り全部。ASIN 昇順)
  ④ 上記で埋まらなければ、①②の元の並び順で再採掘 (fresh も含む)
  --asins 明示指定は上記に関係なく常に先頭で通る。--limit (既定 20) は最後に適用。
  select_mining_targets (#6602) はこの結果に K8 の ledger による鮮度判定を重ねる。
  agy が止まっていた回の分 (0 件だった ASIN / agy 抜きで書いた experience.json) は
  7 日後から取り直す。1 run AGY_RETRY_PER_RUN 件まで・検索表示の多い順。

ソースアダプタ (各アダプタは candidate テキスト群 [{text, source_type, source_url}]
を返す。**必要な env/secret が無い・API がエラーのときは stderr warning + 空リストで
skip し、他レーンを止めない**):
  - gather_antigravity     : agy (Antigravity CLI, K8 WSL2 ホスト側でファイルベース認証
                              済み) のヘッドレス実行による Web 検索要約。当初は
                              GEMINI_API_KEY + Google Search grounding だったが、無料枠
                              クォータをすぐ使い切る問題が判明したため置換した
                              (owner 判断、2026-07-15)。**他のソースで 1 件も
                              抽出できなかった ASIN だけ呼ぶ** (amazon-home-ops#459)
  - gather_third_party     : per_asin/third_party_sources.json + news.json の URL 本文 fetch
  - gather_threads         : THREADS_ACCESS_TOKEN + keyword_search API
  - gather_youtube_opportunistic : per_asin/youtube.json に既存エントリがある場合のみ字幕取得
  - gather_yahoo_aggregate : EXPERIENCE_RAW_DIR (crawl_yahoo_reviews.py の出力) のローカル生データ

gemma 抽出・検証 (extract_snippets):
  各 candidate テキストを gemma (Ollama /api/generate, format=json, think=false) に渡し、
  商品名/ブランドへの言及 (entailment) を判定した上で、体験談/比較/安全/シーン/不満の
  観点 (aspect) ごとに 60〜160 字の日本語要約 snippet を抽出させる。商品一致しない
  candidate は破棄する。

usable_as の割当はコード側で固定 (gemma に任せない):
  yahoo_review_aggregate / antigravity -> "paraphrase"
  blog / news / threads / youtube      -> "quote"

出力: data/raw/per_asin/<ASIN>/experience.json
  snippets 0 件の ASIN はファイルを書かない (空ファイルで per_asin を汚さない)。

Usage:
    python scripts/mine_experience.py --asins B0XXXXXXXX,B0YYYYYYYY
    python scripts/mine_experience.py --limit 20
    python scripts/mine_experience.py --dry-run
"""
from __future__ import annotations

import argparse
import contextlib
import functools
import json
import logging
import os
import pathlib
import re
import subprocess
import sys
import threading
import time
import urllib.parse
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone
from typing import Any

import requests

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import brand_normalizer  # noqa: E402
from experience_rejects import drop_rejected  # noqa: E402
import source_pages  # noqa: E402
from fetch_cross_search import extract_search_keyword  # noqa: E402
from filter_raw_per_asin import exclude_title_only  # noqa: E402
import video_rejects  # noqa: E402
from product_page_match import Catalog, ProductPageMatcher, load_catalog_titles  # noqa: E402
from score_per_asin_info import is_search_result_url  # noqa: E402
from self_domain import SELF_DOMAIN_SUFFIXES, is_self_domain  # noqa: E402,F401

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("mine_experience")

PER_ASIN_DIR = pathlib.Path("data/raw/per_asin")
DEFAULT_AUDIT_PATH = pathlib.Path("data/analytics/answerability_audit.json")
DEFAULT_REWRITE_QUEUE_DIR = pathlib.Path("data/rewrite_queue")
DEFAULT_AMAZON_JSON = pathlib.Path("data/raw/amazon.json")
DEFAULT_ARTICLES_DIR = pathlib.Path("data/articles")
DEFAULT_LIMIT = 20
OUT_NAME = "experience.json"

# #4841: 90日 = 四半期相当。#6602 の ledger 側 MINING_REFRESH_DAYS (30日) より
# 意図的に長い — このレーンの主目的は「一度も採掘していない ASIN」「記事が
# リライトされて素材が古くなった ASIN」を優先することで、期限切れだけを理由に
# 掘り直す量は絞る (未採掘の供給を圧迫しないため)。実測に基づく確定値ではなく、
# 経験則の暫定値。
DEFAULT_REMINE_AFTER_DAYS = 90

# 未採掘プールの並び (#7952 の後続)。未採掘のバックログは新着の流入と同じ枠を
# 取り合っていて、1 日あたり約 10 件しか減らない (2026-10-21→28 の実測)。全件を
# 掘り終えるのは繁忙期 (12 月) の後になるので、検索で既に表示されている記事から
# 先に素材を付ける。公開直後の記事は表示がまだ付かないので、新着優先 (#6602) は
# NEW_ARTICLE_DAYS 以内に限って先頭に残す。
# K8 の記事レーンが「出典は届いたが体験談素材が無い」ので書くのを見送った商品の印 (#4841 B)。
# 記事レーンは素材を待って 2 日後に書くので、ここに載った商品を先に掘る
DEFAULT_SOURCE_STATUS = pathlib.Path("data/source_status.json")
DEFAULT_GSC_BY_PAGE = pathlib.Path("data/analytics/history/gsc_by_page.jsonl")
DEMAND_WINDOW_DAYS = 28
NEW_ARTICLE_DAYS = 7
_PRODUCT_PAGE_RE = re.compile(r"/products/(b0[a-z0-9]{8})/", re.IGNORECASE)

DEFAULT_OLLAMA_URL = "http://localhost:11434"
# amazon-navi-brain#39 Step 0-c: #4528実測 (実プロンプト最大1,098 token、既定4096に
# 対し3.7倍の余裕) を踏まえた暫定値。ollamaは num_ctx 超過時に入力を無言で約半分に
# 切り詰める (#4528で実測済みの罠) ため、未設定のまま記事を厚くするのが最も危険。
# 8192 は K8 実測前の暫定値であり、決め切った値ではない。
DEFAULT_NUM_CTX = 8192
DEFAULT_EXPERIENCE_MODEL = "gemma4:26b-a4b-it-qat"
DEFAULT_EXPERIENCE_RAW_DIR = pathlib.Path.home() / ".omochairo" / "yahoo_reviews_raw"

THREADS_ENDPOINT = "https://graph.threads.net/v1.0/keyword_search"

ANTIGRAVITY_TIMEOUT_S = 120
# agy に --model を渡さないと CLI 側の既定モデルに乗る。既定は agy のバージョン
# 更新で黙って動く (実測: `agy --output-format json` の応答にモデル名は入らない
# ため、production からは何に乗っているか観測できない) ので明示ピンする。
# 値の根拠は scripts/bench_agy_model.py の実測 (docs/ANTIGRAVITY_MODEL_BENCH.md)。
# (2026-12-20 に hydrogen-low から helium-low へ替えた。費用のため。ベンチは helium では未実施)
DEFAULT_ANTIGRAVITY_MODEL = "gemini-helium-low"

# run 単位のサーキットブレーカー (#6602)。
#
# 2026-09-11 から agy の Web 検索ツールが `no summary returned from GenerateContent`
# で失敗し続け、モデルが代わりに RunCommand を試みて print モードで auto-deny →
# **exit 0 の空応答**になった。モデル (flash-low / pro-low) にも agy のバージョン
# (1.1.28 / 1.2.2) にも依らない。空応答リトライ (#6578) は 1 ASIN あたり約 61 秒を
# 3 回とも空で使い切り、それが 18 ASIN 続いて mine ステップの 45 分 timeout に
# 当たり、末尾の ASIN が落ちた (3 日連続)。
#
# 閾値 3 の根拠は直近 7 run の「全試行が空だった ASIN」の最大連続数:
# 正常な日は 0〜2、壊れた日は 10〜18。3 で両者が分かれる。
#
# 開いたら **その run の間は戻さない**。half-open で様子を見ると壊れた日に
# 1 回ずつ 61 秒払い続けるうえ、1 run の中で直るのを待つ理由がない (翌日の run が
# 閉じた状態から始まる)。
AGY_BREAKER_THRESHOLD = 3

# agy の個人 quota 切れ。2026-09-29 の定時 run で全商品が exit 3 + この文言で
# 落ちた (「Resets in 11h…」)。run の間に戻らないので 1 回で breaker を開く。
# 非ゼロ終了は breaker の連続失敗に数えない設計なので、これが無いと summary は
# `failed 1` のまま warning も出ず、書けた件数だけが 25 → 14 に落ちて緑で終わっていた。
_AGY_QUOTA_RE = re.compile(r"RESOURCE_EXHAUSTED|quota reached", re.IGNORECASE)
# ピンしたモデル名が agy から消えた。2026-11 末に gemini-3.8-flash-* が消え、
# 全商品が exit 1 + `invalid model selection ... is not recognized as a known model`
# で即失敗していた (antigravity の素材が 11-30 に 18 件・12-01 に 0 件)。即座に返るので
# 連続失敗にも数えられず、warning も出ないまま他レーンの分だけ書けて緑で終わる。
# quota 切れと同じく run の間に戻らないので 1 回で breaker を開く。
_AGY_MODEL_GONE_RE = re.compile(
    r"invalid model selection|not recognized as a known model", re.IGNORECASE,
)

# 出典 URL の収集 (#6588 の probe を受けて)。
# 自社ドメインは **必ず除く**。probe で navi.omcha.jp の当該 ASIN 記事そのものと
# omcha.jp が「購入者の口コミ」の出典として返ってきた。自分の書いた記事を自分の
# 記事の根拠に取り込む循環になる。判定は self_domain に共通化してある (#6593)。
# Gemini の検索グラウンディングは実 URL でなく不透明なリダイレクト URL を返す。
# 302 を辿らないと実 URL が分からないので、収集時に解決して保存する。
GROUNDING_REDIRECT_HOST = "vertexaisearch.cloud.google.com"
GROUNDING_REDIRECT_PATH = "/grounding-api-redirect/"
ANTIGRAVITY_MAX_SOURCE_URLS = 6
AGY_NAME_MAX_CHARS = 80  # agy に渡す商品名に使う題の長さ。題の後ろのほうは宣伝の語が多い
_URL_RE = re.compile(r"https?://[^\s<>\"'）\]\[|、。]+")

_ASIN_RE = re.compile(r"^B0[A-Z0-9]{8}$")
_YT_ID_RE = re.compile(r"(?:v=|youtu\.be/|/shorts/)([A-Za-z0-9_-]{11})")

REQUEST_TIMEOUT = 20
GEMMA_REQUEST_TIMEOUT = 180
MAX_CANDIDATE_TEXT_LEN = 4000
_MAX_EXTRA_RETRIES = 2  # 初回 + 2 リトライ
_RETRY_SLEEP_SECONDS = 2.0

HONEST_UA = "omochairo-experience-bot/1.0 (+https://navi.omcha.jp/)"


# run 単位の「応答しないホスト」skip (#6602)。
#
# 2026-09-14 の定時 run で mine ステップが **44 分 09 秒** (step timeout 45 分に
# 残り 51 秒) だった。agy が復旧して 20 件とも応答した結果、出典 URL の解決と
# third_party 取得が増え、www.biccamera.com / www.yodobashi.com への
# REQUEST_TIMEOUT (20s) が 18 回 = 約 6 分を空費していた。
#
# この 2 ホストは K8 から**一度も応答していない** (09-09 / 09-10 / 09-14 の 3 run で
# 言及 42 件中 42 件が timeout)。ホスト名を決め打ちで塞ぐと、他のホストが同じ
# 挙動になったときにまた踏むので、「その run で 1 回 timeout したホストは残りで
# 叩かない」をアダプタ層に置く。アダプタで判定するのは、grounding redirect の
# 302 を辿った先 (最初の URL からは実ホストが分からない) にも効かせるため。
#
# 数えるのは timeout だけ。403 / 404 / 名前解決失敗は即座に返るので時間を払わない。
# Ollama は 1 回の遅い応答で止めると run が丸ごと死ぬので対象外にする (exempt)。
class DeadHostSkipped(requests.ConnectionError):
    """この run で既に timeout したホストへのリクエストを送らずに落とす。"""


class DeadHostAdapter(requests.adapters.HTTPAdapter):
    def __init__(self, *args, exempt_hosts: frozenset[str] = frozenset(), **kwargs):
        super().__init__(*args, **kwargs)
        self.exempt_hosts = exempt_hosts
        self.dead_hosts: set[str] = set()
        self.skipped = 0

    def send(self, request, *args, **kwargs):
        host = (urllib.parse.urlsplit(request.url).hostname or "").lower()
        if host in self.dead_hosts:
            self.skipped += 1
            raise DeadHostSkipped(f"{host} はこの run で timeout 済み — 送らない", request=request)
        try:
            return super().send(request, *args, **kwargs)
        except requests.Timeout:
            if host and host not in self.exempt_hosts and host not in self.dead_hosts:
                self.dead_hosts.add(host)
                logger.warning("%s が timeout — この run の残りでは叩かない", host)
            raise

    def summary(self) -> dict:
        return {"hosts": sorted(self.dead_hosts), "skipped_requests": self.skipped}


def make_session(ollama_url: str = DEFAULT_OLLAMA_URL) -> tuple[requests.Session, DeadHostAdapter]:
    ollama_host = (urllib.parse.urlsplit(ollama_url).hostname or "").lower()
    adapter = DeadHostAdapter(exempt_hosts=frozenset({ollama_host}))
    session = requests.Session()
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    return session, adapter


# --------------------------------------------------------------------------
# 区分別計時 (#6602 P2: 観測のみ・挙動は変えない)
#
# 1 run の所要を agy (agy CLI の subprocess 実行) / gemma (Ollama /api/generate
# のリクエスト) / http (third_party・threads・youtube・agy 出典 URL 解決の fetch) /
# other (残差) に分ける。other は壁時計 (wall_seconds) から
# ほかの 3 区分を引いた残差。gemma はさらに
# Ollama 応答の prompt_eval_duration (読込) / eval_duration (生成) を ns 単位で
# 積算し、呼び出し回数・トークン数 (prompt_eval_count / eval_count) も集計する。
# --------------------------------------------------------------------------
class TimingTracker:
    def __init__(self) -> None:
        self.seconds: dict[str, float] = {"agy": 0.0, "gemma": 0.0, "http": 0.0, "other": 0.0}
        self.gemma_calls = 0
        self.gemma_prompt_eval_ns = 0
        self.gemma_eval_ns = 0
        self.gemma_prompt_eval_count = 0
        self.gemma_eval_count = 0
        self._lock = threading.Lock()

    def add(self, bucket: str, elapsed_s: float) -> None:
        with self._lock:
            self.seconds[bucket] = self.seconds.get(bucket, 0.0) + elapsed_s

    def record_gemma_response(self, payload: Any) -> None:
        """Ollama /api/generate の応答本体から読込/生成の内訳を積算する。
        フィールドが無い (旧バージョン等) 場合は 0 のまま静かに無視する。"""
        if not isinstance(payload, dict):
            return
        self.gemma_calls += 1
        for key, attr in (
            ("prompt_eval_duration", "gemma_prompt_eval_ns"),
            ("eval_duration", "gemma_eval_ns"),
        ):
            v = payload.get(key)
            if isinstance(v, (int, float)):
                setattr(self, attr, getattr(self, attr) + v)
        for key, attr in (
            ("prompt_eval_count", "gemma_prompt_eval_count"),
            ("eval_count", "gemma_eval_count"),
        ):
            v = payload.get(key)
            if isinstance(v, (int, float)):
                setattr(self, attr, getattr(self, attr) + v)

    def summary(self) -> dict:
        return {
            "seconds": {k: round(v, 3) for k, v in self.seconds.items()},
            "gemma_calls": self.gemma_calls,
            "gemma_prompt_eval_seconds": round(self.gemma_prompt_eval_ns / 1e9, 3),
            "gemma_eval_seconds": round(self.gemma_eval_ns / 1e9, 3),
            "gemma_prompt_eval_count": self.gemma_prompt_eval_count,
            "gemma_eval_count": self.gemma_eval_count,
        }


@contextlib.contextmanager
def _timed(timing: TimingTracker | None, bucket: str):
    """timing が None なら計測コストすら払わない (テストの大半は timing 無指定)。"""
    if timing is None:
        yield
        return
    start = time.monotonic()
    try:
        yield
    finally:
        timing.add(bucket, time.monotonic() - start)


# usable_as のコード側固定割当 (gemma には判定させない)
_USABLE_AS_MAP = {
    "yahoo_review_aggregate": "paraphrase",
    "antigravity": "paraphrase",
    "blog": "quote",
    "news": "quote",
    "threads": "quote",
    "youtube": "quote",
}

EXTRACTION_PROMPT_TEMPLATE = """あなたは商品レビュー記事の素材抽出アシスタントです。

# 商品名
{product_name}

# ブランド
{brand}

# 対象テキスト
{text}

上記テキストが、商品『{product_name}』(ブランド: {brand}) への言及を実際に含むかを判定してください。
含む場合、体験談・比較・安全・シーン・不満のいずれかの観点 (aspect) ごとに、60〜160字の日本語要約
snippet を抽出してください (該当する観点が無ければ省略してよい)。
次の JSON スキーマだけを出力してください (他の説明文は一切含めない):
{{"entailed": true または false, "snippets": [{{"aspect": "体験談|比較|安全|シーン|不満", "text": "60〜160字の日本語要約", "confidence": "high|medium|low"}}]}}
"""

# navi-brain#308: 抽出の段は「この商品への言及があるか」しか見ないので、比較記事や同じ
# メーカーの別の型の感想がそのまま残る。書く前に、全文をまとめて 1 回だけ見直す。
OTHER_PRODUCT_PROMPT_TEMPLATE = """次の文は、ある商品の口コミ・体験談として集めた要約です。
別の商品の話が混ざっていないかを調べてください。

# この商品
{title}

# 文
{numbered}

各文について、この商品の話として読めるなら same、別の商品の話だと文の中身からはっきり分かるなら other とします。

other にするのは次のどちらかだけです:
- 文に出てくる商品名・型・キャラクター・セット名が、この商品と食い違う
- 書かれている遊び方・機能・部品が、この商品ではありえない

次は same です:
- 商品名が出てこない、一般的な感想
- この商品と別の商品を比べていて、この商品の話も入っている文
- 同じ商品の色違い・呼び方の違い、判断に迷う文

次の JSON だけを出力してください。other の文だけを並べ、無ければ空にします:
{{"other": [{{"no": 文の番号, "product": "その文が話している商品"}}]}}
"""

# 1 回目の印には「この商品の別名」「比べているだけの文」も混ざる。印が付いた文だけを
# 1 件ずつ聞き直す (2027-01-02 の試しでは、誤った印 23 件のうち 6 件が外れ、正しい印は 24 件中 21 件残った)。
OTHER_PRODUCT_CONFIRM_TEMPLATE = """ある商品の口コミとして集めた要約が、本当にその商品の話かを確かめます。

この商品: {title}
要約: {text}

この要約は「{other}」という別の商品の話ではないか、という疑いがあります。要約の中身を読み、次のどちらかを選んでください。
- different: 要約が話しているのは、この商品とは別の物だと中身からはっきり言える
- same: この商品の話として読める。この商品の別名・略称・色違いを指している。一般的な感想で、どちらとも言えない
JSON だけを出力: {{"verdict": "different または same"}}
"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _load(path: pathlib.Path) -> Any:
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None


def _items(data: Any) -> list:
    if isinstance(data, dict):
        v = data.get("items")
        return v if isinstance(v, list) else []
    return data if isinstance(data, list) else []


def _html_to_text(html: str) -> str:
    """本文 HTML → プレーンテキスト。bs4 があれば使い、無ければ正規表現で最小ストリップ。"""
    try:
        from bs4 import BeautifulSoup  # type: ignore

        soup = BeautifulSoup(html, "html.parser")
        for tag in soup(["script", "style", "noscript"]):
            tag.decompose()
        text = soup.get_text(separator="\n")
    except ImportError:
        text = re.sub(r"<script.*?</script>|<style.*?</style>", " ", html, flags=re.S | re.I)
        text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n", text)
    return text.strip()


# --------------------------------------------------------------------------
# 対象 ASIN 選定
# --------------------------------------------------------------------------

_ARTICLE_STEM_RE = re.compile(r"^\d{4}-\d{2}-\d{2}-(B0[A-Z0-9]{8})$")


def _article_paths_by_asin(articles_dir: pathlib.Path) -> dict[str, pathlib.Path]:
    """articles_dir 内の記事 JSON から ASIN -> ファイルパス の対応を作る。

    ファイル名は `<公開日>-<ASIN>.json`。稀にリライトで同じ ASIN の新しい日付の
    ファイルが増えたまま古い方が残ることがある (2026-09-16 実測 2 件)。
    `sorted(glob(...))` はファイル名昇順 = 日付昇順なので、後勝ちで一番新しい
    ファイルが残る。"""
    out: dict[str, pathlib.Path] = {}
    if not articles_dir.is_dir():
        return out
    for f in sorted(articles_dir.glob("*.json")):
        if f.name.endswith(".seo.json"):
            continue
        m = _ARTICLE_STEM_RE.match(f.stem)
        if m:
            out[m.group(1)] = f
    return out


def _article_published_on(path: pathlib.Path) -> str:
    """記事ファイル名 `<公開日>-<ASIN>.json` の公開日 (YYYY-MM-DD)。

    ephemeral runner は amazon repo を `fetch-depth: 1` で clone するため、
    git の commit 日時は全記事が同じ 1 コミットに潰れて使えない。mtime も
    checkout 時刻に均される (_article_last_modified のコメント参照)。
    ファイル名だけが新旧の判る情報で、かつ追加コストがゼロ。
    """
    m = _ARTICLE_STEM_RE.match(path.stem)
    return path.stem[:10] if m else ""


def load_product_impressions(
    path: pathlib.Path, window_days: int = DEMAND_WINDOW_DAYS,
) -> dict[str, int]:
    """gsc_by_page.jsonl から、商品ページ (/products/<asin>/) の直近 window_days 日の
    表示回数を ASIN ごとに合計する。窓の終端はファイル中の最新日 (GSC は数日遅れで
    着くので、実行日を基準にすると窓が欠ける)。無い・壊れているときは空 = 公開日順のまま。"""
    rows: list[tuple[str, str, int]] = []
    try:
        with path.open(encoding="utf-8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                    m = _PRODUCT_PAGE_RE.search(r["page"])
                    if m:
                        rows.append((r["date"], m.group(1).upper(), int(r.get("impressions") or 0)))
                except (ValueError, KeyError, TypeError):
                    continue
    except OSError:
        return {}
    if not rows:
        return {}
    try:
        start = (date.fromisoformat(max(d for d, _, _ in rows)) - timedelta(days=window_days - 1)).isoformat()
    except ValueError:
        return {}
    out: dict[str, int] = {}
    for d, asin, imp in rows:
        if d >= start and imp > 0:
            out[asin] = out.get(asin, 0) + imp
    return out


def _experience_generated_at(asin: str, base: pathlib.Path) -> datetime | None:
    payload = _load(base / asin / OUT_NAME)
    return _parse_iso(payload.get("generated_at")) if isinstance(payload, dict) else None


def _has_experience(asin: str, base: pathlib.Path) -> bool:
    return (base / asin / OUT_NAME).exists()


def _article_last_modified(path: pathlib.Path) -> datetime | None:
    """記事ファイルの最終更新日時。git commit 日時を優先し、取れなければ
    ファイルの mtime にフォールバックする。

    git checkout はファイルの mtime をチェックアウト時刻に均してしまう
    (scripts/build_post.py の _load_git_history と同じ理由) ため、
    「リライトされたか」の判定を mtime だけに頼ると新規 checkout 直後は
    全記事が「たった今更新された」ことになり誤判定する。"""
    try:
        res = subprocess.run(
            ["git", "log", "-1", "--format=%cI", "--", str(path)],
            capture_output=True, text=True, timeout=10,
        )
        out = (res.stdout or "").strip()
        if res.returncode == 0 and out:
            return datetime.fromisoformat(out).astimezone(timezone.utc)
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
    except OSError:
        return None


def _needs_remine(
    asin: str, generated: datetime, *, article_paths: dict[str, pathlib.Path],
    remine_after_days: int, now: datetime,
) -> bool:
    age_days = (now - generated).total_seconds() / 86400
    if age_days >= remine_after_days:
        return True
    path = article_paths.get(asin)
    if path is None:
        return False
    modified = _article_last_modified(path)
    return modified is not None and modified > generated


def writer_material_requests(path: pathlib.Path = DEFAULT_SOURCE_STATUS) -> list[str]:
    """記事レーンが素材待ちで見送った ASIN (待ちの期限が近い順)。読めなければ空 (#4841 B)。

    source_status.material_requested_asins と同じ条件 (このスクリプトは Linux の runner で
    scripts. パッケージとして動くので、ファイルを直接読む)。
    """
    data = _load(path)
    if not isinstance(data, dict):
        return []
    out = []
    for asin, e in data.items():
        if (isinstance(asin, str) and _ASIN_RE.match(asin) and isinstance(e, dict)
                and e.get("material_requested")
                and e.get("state") in ("writable", "writable_article")):
            # 書く順番がまだ来ていない在庫 (material_ahead・navi-brain#287) は後ろ
            out.append((bool(e.get("material_ahead")), str(e.get("material_wait_until") or ""), asin))
    return [a for *_, a in sorted(out)]


def select_targets(
    limit: int = DEFAULT_LIMIT,
    asins: list[str] | None = None,
    audit_path: pathlib.Path = DEFAULT_AUDIT_PATH,
    rewrite_queue_dir: pathlib.Path = DEFAULT_REWRITE_QUEUE_DIR,
    *,
    base: pathlib.Path = PER_ASIN_DIR,
    articles_dir: pathlib.Path = DEFAULT_ARTICLES_DIR,
    remine_after_days: int = DEFAULT_REMINE_AFTER_DAYS,
    now: datetime | None = None,
    gsc_by_page_path: pathlib.Path = DEFAULT_GSC_BY_PAGE,
    source_status_path: pathlib.Path = DEFAULT_SOURCE_STATUS,
) -> list[str]:
    """#4841: 未採掘優先で対象を選ぶ純粋関数。

    候補の順序 (重複除去は従来どおり):
      0. K8 の記事レーンが素材待ちで見送った商品のうち experience.json が無いもの
         (data/source_status.json の material_requested。記事はまだ無い。#4841 B)
      1. answerability_audit.json / rewrite_queue/*.json 由来で experience.json
         が無い ASIN
      2. 同じ由来で再採掘が必要な ASIN (generated_at が remine_after_days より
         古い、または記事ファイルが generated_at より後に更新されている)
      3. 記事はあるが experience.json が無い ASIN (未採掘の残り全部)。
         a. 公開から NEW_ARTICLE_DAYS 以内の記事 (新着優先 #6602、公開日の新しい順)
         b. 検索で表示されている記事 (直近 DEMAND_WINDOW_DAYS 日の表示回数の多い順)
         c. 残り (公開日の新しい順)
         同順位の中は ASIN 昇順で決定的。GSC のファイルが無ければ全体が公開日順
      4. 上記で埋まらなければ、従来どおりの順序で再採掘 (① ②の元の並び順)

    `asins` (--asins 明示指定) は上記の規則に関わらず常に先頭で通す (デバッグ用)。
    `limit` (0以下で無制限) は最後に結果全体へ適用する。
    """
    now = now or datetime.now(timezone.utc)

    pool: list[str] = []
    seen: set[str] = set()

    def _add(a: Any) -> None:
        if isinstance(a, str) and _ASIN_RE.match(a) and a not in seen:
            seen.add(a)
            pool.append(a)

    audit = _load(audit_path)
    if isinstance(audit, dict):
        for p in audit.get("pages", []) or []:
            if isinstance(p, dict):
                _add(p.get("asin"))

    if rewrite_queue_dir.is_dir():
        for f in sorted(rewrite_queue_dir.glob("*.json")):
            data = _load(f)
            if isinstance(data, dict):
                _add(data.get("asin"))

    explicit = list(dict.fromkeys(a for a in (asins or []) if isinstance(a, str) and _ASIN_RE.match(a)))
    explicit_set = set(explicit)

    writer_waiting = [
        a for a in writer_material_requests(source_status_path)
        if a not in explicit_set and not _has_experience(a, base)
    ]

    article_paths = _article_paths_by_asin(articles_dir)

    never_mined: list[str] = []
    need_remine: list[str] = []
    for a in pool:
        if a in explicit_set:
            continue
        generated = _experience_generated_at(a, base)
        if generated is None:
            never_mined.append(a)
        elif _needs_remine(a, generated, article_paths=article_paths,
                            remine_after_days=remine_after_days, now=now):
            need_remine.append(a)

    # #6602: 未採掘の残りは **公開日の新しい順** に掘る (新着優先)。
    # 記事の流入 (20〜27 件/日) が mining の limit と同程度なので、ASIN 昇順の
    # ままだと新着が 2,400 件のバックログの後ろに回り、**書かれたその日に素材が
    # 付かない**。新着を先に消化し、バックログは残差で削る。
    # sorted(..., reverse=True) は安定ソートなので、同じ公開日の中は ASIN 昇順
    # (下の sorted の結果) がそのまま残り、選定は決定的なままになる。
    unmined_pool = sorted(
        sorted(
            asin for asin in article_paths
            if asin not in seen and asin not in explicit_set and not _has_experience(asin, base)
        ),
        key=lambda a: _article_published_on(article_paths[a]),
        reverse=True,
    )
    # 繁忙期前にバックログを全部は掘り切れないので、新着の次は検索で表示されている
    # 記事を表示回数の多い順に掘る (定数のコメント参照)。sorted は安定なので、
    # 同じ区分・同じ表示回数の中は上の公開日順がそのまま残る。
    impressions = load_product_impressions(gsc_by_page_path)
    new_since = (now - timedelta(days=NEW_ARTICLE_DAYS)).date().isoformat()

    def _unmined_rank(asin: str) -> tuple[int, int]:
        if _article_published_on(article_paths[asin]) >= new_since:
            return (0, 0)
        imp = impressions.get(asin, 0)
        return (1, -imp) if imp > 0 else (2, 0)

    unmined_pool.sort(key=_unmined_rank)

    ordered: list[str] = []
    ordered_seen: set[str] = set(explicit)
    for group in (writer_waiting, never_mined, need_remine, unmined_pool, pool):
        for a in group:
            if a not in ordered_seen:
                ordered_seen.add(a)
                ordered.append(a)

    result = explicit + ordered
    if limit and limit > 0:
        result = result[:limit]
    return result


# 鮮度を見た対象選定 (#6602)。
#
# select_targets は並び順の先頭 limit 件で切るだけなので、**毎日同じ先頭を
# 掘り直していた**。2026-09-07〜13 の 7 run で延べ 133 回マイニングして ASIN は
# 30 種類、8 ASIN は 7 日間毎日。一方で候補 80 件のうち 61 件は一度も掘られて
# いなかった。limit を上げ下げしても先頭を回すことは変わらない。
#
# 鮮度の判定は 2 つの記録を使い分ける:
#
# - **書けた ASIN**: リポジトリの experience.json の generated_at が正。消えない。
# - **書けなかった ASIN / agy が死んでいた回**: K8 の named volume 上の ledger。
#   run_asin は snippets 0 件のときファイルを書かないので、リポジトリには
#   「試した」痕跡が残らない (本文の生存者バイアス)。
#
# ledger を volume に置くのは、**消えても書けなかった ASIN を 1 巡余計に試すだけ**
# だから (N3 の埋め込みキャッシュと同じ判断)。public リポジトリに毎日の試行履歴を
# 積む理由がない。母艦から読めない代わりに、選定の内訳を Job Summary に出す。
MINING_REFRESH_DAYS = 30   # Yahoo 原文の --refresh-days と同じ。入力が変わらない間は掘り直さない
NO_YIELD_RETRY_DAYS = 30   # 0 件だった ASIN も、原文が更新されるまでは再試行しても同じ
# agy が止まっていた回 (ledger の agy が ok 以外) は上の 30 日を当てはめない。
# agy 抜きで書いた回も、0 件だった回も、7 日後に取り直す (agy の週の枠が戻る周期。
# 特定の商品で agy が毎回失敗しても、枠を取るのは週 1 回で済む)。
AGY_DEGRADED_REFRESH_DAYS = 7
# 取り直し (上の 2 種の合計) は 1 run この件数まで。停止が数日続くと数百件たまるので、
# 一度に掘ると agy の週の枠を使い切る (amazon-home-ops#459)。枠は過去の実績で
# 週 130〜165 回なので、取り直しは週 35 回に抑える。
AGY_RETRY_PER_RUN = 5
# agy の枠は K8 の外の PC とも共有で、全件に呼ぶと週の途中で切れる (amazon-home-ops#459)。
# 他のソースで書けた ASIN には agy を呼ばず、ledger の agy 欄にこの印を残す。
# 止まっていたわけではないので、取り直し (AGY_RETRY_REASONS) の対象にしない。
AGY_NOT_NEEDED = "not_needed"
LEDGER_NAME = "mining_ledger.json"

# 優先順。未処理を最優先にし、同じ区分の中は古いものから
REASON_ORDER = ("explicit", "never", "agy_degraded", "agy_no_yield", "no_yield_retry", "stale")
# 同じ順位で、1 run の上限を分け合う区分。並びは検索表示の多い順
AGY_RETRY_REASONS = ("agy_degraded", "agy_no_yield")
SKIP_REASONS = ("fresh", "no_yield_recent", "agy_retry_wait")


def default_ledger_path() -> pathlib.Path:
    raw_dir = os.environ.get("EXPERIENCE_RAW_DIR", str(DEFAULT_EXPERIENCE_RAW_DIR))
    return pathlib.Path(os.environ.get("EXPERIENCE_LEDGER", str(pathlib.Path(raw_dir) / LEDGER_NAME)))


def _parse_iso(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def load_ledger(path: pathlib.Path) -> dict:
    """ledger を読む。無い・壊れているときは空で始める (掘り直しが増えるだけで害は無い)。"""
    if not path.exists():
        logger.info("マイニング ledger %s は未作成 — 空で開始します", path)
        return {}
    data = _load(path)
    if not isinstance(data, dict) or not isinstance(data.get("asins"), dict):
        logger.warning("マイニング ledger %s が読めません — 空で開始します", path)
        return {}
    return data["asins"]


def save_ledger(path: pathlib.Path, entries: dict) -> None:
    """途中で打ち切られても壊れないよう、tmp に書いてから置き換える。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(
        json.dumps({"version": 1, "asins": entries}, ensure_ascii=False, indent=1),
        encoding="utf-8",
    )
    os.replace(tmp, path)


def _agy_down(entry: dict | None) -> bool:
    """ledger の最終試行で agy を呼んだのに効いていなかったか。"""
    return entry is not None and entry.get("agy") not in ("ok", AGY_NOT_NEEDED)


def classify_target(
    asin: str, *, base: pathlib.Path, ledger: dict, now: datetime,
) -> tuple[str, datetime | None]:
    """(区分, 並べ替えに使う最終日時) を返す。区分は REASON_ORDER か SKIP_REASONS。"""
    exp = _load(base / asin / OUT_NAME)
    generated = _parse_iso(exp.get("generated_at")) if isinstance(exp, dict) else None
    entry = ledger.get(asin) if isinstance(ledger.get(asin), dict) else None
    last_attempt = _parse_iso(entry.get("last_attempt")) if entry else None

    if generated is not None:
        # この experience.json は agy 抜きで書かれたままか。written はこのファイルを
        # 書いた回、degraded は「取り直したが agy がまた止まっていて残した」回
        degraded = _agy_down(entry) and last_attempt is not None and (
            bool(entry.get("degraded"))
            or (bool(entry.get("written")) and last_attempt >= generated)
        )
        if degraded:
            # 期限切れ (stale) より先に判定する。stale に落とすと、上限と
            # 「素材を減らさない」の確認を通らずに掘り直される
            waited = min((now - generated).days, (now - last_attempt).days)
            return ("agy_degraded" if waited >= AGY_DEGRADED_REFRESH_DAYS else "fresh"), generated
        # 取り直しても素材が増えず残した回 (kept) は、その日に確かめ直したものとして数える
        checked = generated
        if entry and entry.get("kept") and last_attempt is not None:
            checked = max(generated, last_attempt)
        if (now - checked).days >= MINING_REFRESH_DAYS:
            return "stale", generated
        return "fresh", generated

    if last_attempt is None:
        return "never", None
    days = (now - last_attempt).days
    if _agy_down(entry):
        return ("agy_no_yield" if days >= AGY_DEGRADED_REFRESH_DAYS else "agy_retry_wait"), last_attempt
    if days < NO_YIELD_RETRY_DAYS:
        return "no_yield_recent", last_attempt
    return "no_yield_retry", last_attempt


def select_mining_targets(
    limit: int = DEFAULT_LIMIT,
    asins: list[str] | None = None,
    *,
    base: pathlib.Path = PER_ASIN_DIR,
    ledger: dict | None = None,
    now: datetime | None = None,
    audit_path: pathlib.Path = DEFAULT_AUDIT_PATH,
    rewrite_queue_dir: pathlib.Path = DEFAULT_REWRITE_QUEUE_DIR,
    articles_dir: pathlib.Path = DEFAULT_ARTICLES_DIR,
    remine_after_days: int = DEFAULT_REMINE_AFTER_DAYS,
    gsc_by_page_path: pathlib.Path = DEFAULT_GSC_BY_PAGE,
    source_status_path: pathlib.Path = DEFAULT_SOURCE_STATUS,
) -> tuple[list[str], dict]:
    """鮮度を見て対象を選ぶ。(targets, report) を返す。

    明示の --asins は鮮度に関係なく先頭に入れる (人が指定したものを黙って落とさない)。
    crawl_yahoo_reviews も同じ関数を使い、原文を取る ASIN と掘る ASIN を揃える。

    候補の母集団は select_targets (#4841) に委ね、audit/rewrite_queue に加えて
    「記事はあるが experience.json が無い ASIN」も含める。ここでの鮮度判定
    (fresh/stale/agy_degraded 等、ledger 込み) は既存の classify_target のまま
    据え置く — select_targets 側の never_mined/need_remine 分類は候補の並び順
    (tie-break) にのみ効く。

    select_targets は experience.json がある ASIN を audit / rewrite_queue 由来しか
    含まないので、agy 抜きで書いた分 (agy_degraded) は ledger から足す。
    agy 停止分の取り直し (AGY_RETRY_REASONS) は合わせて AGY_RETRY_PER_RUN 件までで、
    検索表示の多い順。
    """
    ledger = ledger if ledger is not None else {}
    now = now or datetime.now(timezone.utc)
    explicit = [a for a in (asins or []) if isinstance(a, str) and _ASIN_RE.match(a)]
    # 採掘対象は B0 形式だけ (書籍の ISBN 型 ASIN 等は対象外)。人が明示したものが
    # 落ちたことは黙らずに出す — limit の枠が自動選定で埋まり、指定が無視されたと
    # 気づけなかった (amazon-home-ops#190 の検証 run で踏んだ)。
    rejected = [a for a in (asins or []) if a not in explicit]
    if rejected:
        logger.warning("--asins のうち B0 形式でないものは採掘対象外のため除外: %s", rejected)
    pool = select_targets(
        limit=0, audit_path=audit_path, rewrite_queue_dir=rewrite_queue_dir,
        base=base, articles_dir=articles_dir, remine_after_days=remine_after_days, now=now,
        gsc_by_page_path=gsc_by_page_path, source_status_path=source_status_path,
    )
    writer_waiting = set(writer_material_requests(source_status_path))
    pooled = set(pool)
    pool += [
        a for a in sorted(ledger)
        if a not in pooled and _ASIN_RE.match(a)
        and classify_target(a, base=base, ledger=ledger, now=now)[0] == "agy_degraded"
    ]

    classified: dict[str, tuple[str, datetime | None]] = {}
    for a in pool:
        if a not in explicit:
            classified[a] = classify_target(a, base=base, ledger=ledger, now=now)

    eligible = [(a, r, t) for a, (r, t) in classified.items() if r not in SKIP_REASONS]
    # 区分の優先順 → 区分内は古い順 (never は日時なしなので元の並び順を保つ)。
    # agy 停止分の取り直しだけは 2 区分をまとめて検索表示の多い順
    order = {a: i for i, a in enumerate(pool)}
    impressions = load_product_impressions(gsc_by_page_path)
    oldest = datetime.min.replace(tzinfo=timezone.utc)

    def _rank(x: tuple[str, str, datetime | None]) -> tuple[int, datetime, int, int]:
        a, reason, t = x
        if reason in AGY_RETRY_REASONS:
            return (REASON_ORDER.index(AGY_RETRY_REASONS[0]), oldest, -impressions.get(a, 0), order[a])
        return (REASON_ORDER.index(reason), t or oldest, 0, order[a])

    eligible.sort(key=_rank)

    chosen = [(a, "explicit") for a in dict.fromkeys(explicit)]
    # 明示指定でも、agy 抜きで書いた分は取り直しとして回す (run が agy を先に呼ぶ)。ただの
    # explicit だと、他の素材で足りて agy を呼ばないまま取り直しの対象から外れる (amazon-home-ops#459)。
    # 7 日の待ちの途中でも同じなので、待ちが明けた時点の区分で見る
    after_wait = now + timedelta(days=AGY_DEGRADED_REFRESH_DAYS)
    explicit_degraded = {
        a for a, _ in chosen
        if classify_target(a, base=base, ledger=ledger, now=after_wait)[0] == "agy_degraded"
    }
    retries = 0
    for a, r, _ in eligible:
        if r in AGY_RETRY_REASONS:
            if retries >= AGY_RETRY_PER_RUN:
                continue
            retries += 1
        chosen.append((a, r))
    if limit and limit > 0:
        chosen = chosen[:limit]

    counts: dict[str, int] = {}
    for r, _ in classified.values():
        counts[r] = counts.get(r, 0) + 1
    report = {
        "candidates": len(pool),
        "counts": counts,
        "selected": [
            {"asin": a, "reason": r, "retry_as": "agy_degraded"} if a in explicit_degraded
            else {"asin": a, "reason": r}
            for a, r in chosen
        ],
        "ledger_entries": len(ledger),
        # #4841 B: 記事レーンの素材待ちのうち今回掘る数
        "writer_waiting_selected": sum(1 for a, _ in chosen if a in writer_waiting),
        "limit": limit,
        # explicit は eligible の外から来るので、残数は eligible 由来の採用分だけ引く
        "backlog_remaining": len(eligible) - sum(1 for _, r in chosen if r != "explicit"),
    }
    return [a for a, _ in chosen], report


# --------------------------------------------------------------------------
# 商品名/ブランド解決
# --------------------------------------------------------------------------

def resolve_product_identity(asin: str, base: pathlib.Path = PER_ASIN_DIR) -> tuple[str, str, str]:
    """(title, product_name_query, brand_canonical) を返す。見つからなければ空文字。"""
    item = None
    raw = _load(DEFAULT_AMAZON_JSON)
    if isinstance(raw, dict):
        for i in raw.get("items", []) or []:
            if isinstance(i, dict) and i.get("asin") == asin:
                item = i
                break
    if item is None:
        per = _load(base / asin / "amazon.json")
        if isinstance(per, dict):
            item = per.get("item") if isinstance(per.get("item"), dict) else per

    title = ""
    if isinstance(item, dict) and isinstance(item.get("title"), str):
        title = item["title"]
    if not title:
        return "", "", ""
    try:
        product_name = extract_search_keyword(title)
    except Exception:  # noqa: BLE001 — keyword 抽出失敗は best-effort
        product_name = title
    brand = brand_normalizer.normalize(title).canonical
    return title, product_name, brand


# --------------------------------------------------------------------------
# ソースアダプタ
# --------------------------------------------------------------------------

def build_antigravity_prompt(product_name: str, brand: str) -> str:
    """gather_antigravity が agy に渡すプロンプト。

    bench (scripts/bench_agy_model.py) から同じ文字列を使うために切り出してある。
    ここを変えるとモデル選定の実測前提も変わるので、変更したら bench を回し直す。

    #6588 の probe で決めた形。2 つの指示がどちらも要る:

    - **出典 URL**: 旧プロンプトは出典を求めておらず、このレーンだけ
      `source_url` が空で出所を辿れなかった。
    - **注意点を必ず 1 行**: 出典 URL だけを足すと注意点が押し出される
      (balance 0.56 -> 0.11 と実測)。体験談マイニングは注意点こそが素材の価値
      なので (#3203)、明示して取り戻す。両方入れると現行を上回った
      (balance 1.00 / 注意点 0.67 -> 2.00 / score 0.824 -> 0.912)。

    「原文のまま抜粋しろ」は **書かないこと**。agy が個別ページを開こうとして
    `read_url` が headless で auto-deny され、空応答になる (#6588 実測)。
    """
    return (
        f"Web検索ツールを使って『{product_name} ({brand})』という商品の購入者の"
        "口コミ・評判・使用感を調べ、事実に基づき3〜5行の日本語箇条書きで要約して"
        "ください。**良い点だけでなく、不満・注意点・難点にも必ず1行以上使うこと。**"
        "**各行の末尾に、その内容の出典URLを1つ必ず `出典: <URL>` の形で"
        "付けてください。** 検索結果に出たURLをそのまま書き、URLを作文しないこと。"
        "ファイル操作・コード編集は一切不要です。テキストで直接回答してください。"
    )


def extract_urls(text: str) -> list[str]:
    """本文から URL を重複なく拾う。

    `agy --json-schema` は Web 検索と併用すると無視される (#6588 実測) ので、
    構造化出力には頼れず本文パースになる。markdown リンクの閉じ括弧や日本語の
    句読点を落とす。
    """
    out: list[str] = []
    for raw in _URL_RE.findall(text or ""):
        url = raw.rstrip(").,、。」』>")
        if url and url not in out:
            out.append(url)
    return out


def strip_urls(text: str) -> str:
    """本文から URL を落とす。

    gemma の抽出に渡すのは日本語の本文だけでよい。grounding redirect の URL は
    1 本 300 字超あり、そのまま渡すと入力の大半が URL になる。
    """
    return re.sub(r"[ 	]*(?:出典[:：]\s*)?" + _URL_RE.pattern, "", text or "")


def _page_text(resp: requests.Response) -> str:
    """ページの本文。読めないもの (PDF・壊れた文字コードなど) は空文字。"""
    ctype = (resp.headers.get("Content-Type") or "").lower()
    if ctype and "html" not in ctype and "text" not in ctype:
        return ""
    charset = re.search(r"""charset=["']?([\w-]+)""", ctype)
    try:
        return source_pages.html_to_text(source_pages._decode(
            resp.content[:source_pages.MAX_BYTES], charset.group(1) if charset else None))
    except (UnicodeError, ValueError) as e:
        logger.warning("出典のページを読めない (%s): %s", resp.url[:80], e)
        return ""


def _resolve_sources(
    text: str, *, session: requests.Session | None = None,
    max_urls: int = ANTIGRAVITY_MAX_SOURCE_URLS,
    timing: TimingTracker | None = None,
    matcher: ProductPageMatcher | None = None,
) -> dict[str, str]:
    """本文中の URL のうち使えるものを {本文での表記: 解決先} で返す。

    落とすもの:
      - 到達しない URL (200 以外)。probe では 13〜19% が **作文**だった。
        実在しそうな形をしているので、叩いて確かめる以外に見分ける手が無い。
      - 自社ドメイン (循環の防止)
      - 検索結果ページ (#5490 案B と同じ理由: 体験談が載っていない)
      - `matcher` を渡したとき、その商品の型番も名前も載っていないページ
    """
    session = session or requests.Session()
    out: dict[str, str] = {}
    for url in extract_urls(text):
        if len(set(out.values())) >= max_urls:
            break
        try:
            with _timed(timing, "http"):
                resp = session.get(
                    url, timeout=REQUEST_TIMEOUT, allow_redirects=True,
                    headers={"User-Agent": HONEST_UA},
                )
        except requests.RequestException as e:
            logger.warning("出典 URL の解決に失敗 (%s): %s — 捨てる", url[:80], e)
            continue
        if resp.status_code != 200:
            logger.warning(
                "出典 URL が %s (%s) — 作文か失効とみなして捨てる",
                resp.status_code, resp.url[:80],
            )
            continue
        final = resp.url
        if is_self_domain(final):
            logger.warning("出典 URL が自社ドメイン (%s) — 循環になるので捨てる", final[:80])
            continue
        if is_search_result_url(final):
            continue
        if matcher is not None and final not in out.values() and not matcher.matches(_page_text(resp)):
            logger.warning("出典のページに商品の型番も名前も無い (%s) — 捨てる", final[:80])
            continue
        out[url] = final
    return out


def resolve_source_urls(text: str, **kwargs: Any) -> list[str]:
    """本文中の URL を実 URL に解決し、使えるものだけ重複なく返す (_resolve_sources を参照)。

    ネットワークが死んでいても例外は投げず、「その URL を捨てる」だけにする。
    """
    return list(dict.fromkeys(_resolve_sources(text, **kwargs).values()))


_SOURCE_LABEL_RE = re.compile(r"\[[^\]]*\]\(|出典|参考|ソース|URL|\d", re.IGNORECASE)
_BULLET_RE = re.compile(r"\s*(?:[-*・•]|\d+[.)．])\s*")


def keep_sourced_lines(text: str, urls: set[str]) -> str:
    """出典が `urls` に入っている項目だけを残す。

    プロンプトは「各行の末尾に出典 URL を 1 つ」と頼んでいる。出典だけの行は直前の項目の出典、
    箇条書きの記号で始まらない行は直前の項目の続きとして扱う。出典の無い項目 (前置き・見出しも) は落とす。
    """
    items: list[list[str]] = []
    for line in (text or "").splitlines():
        if not line.strip():
            continue
        has_url = bool(extract_urls(line))
        only_url = has_url and not re.search(r"\w", _SOURCE_LABEL_RE.sub("", _URL_RE.sub("", line)))
        starts = _BULLET_RE.match(line) or (items and extract_urls("\n".join(items[-1])))
        if not items or (starts and not only_url):
            items.append([])
        items[-1].append(line)
    return "\n".join(
        line for item in items if urls.intersection(extract_urls("\n".join(item))) for line in item)


def build_antigravity_argv(prompt: str, model: str | None) -> list[str]:
    """agy の argv を組む。

    `agy --print <prompt> --model X` と書くと --model 以降が prompt に食われる
    (omochairo/amazon#6539 で実測)。draft_sns_reply.build_agy_argv と同じく
    **--model を先に置き prompt は --print= に添付する**形にそろえる。
    model が None/空なら --model を付けない (= CLI 既定モデル)。
    """
    argv = ["agy"]
    if model:
        argv += ["--model", model]
    argv.append(f"--print={prompt}")
    return argv


class AgyCircuitBreaker:
    """agy が連続して何も返さないとき、その run の残りで agy を呼ばない。

    数えるのは「時間を払って何も得られなかった」結果だけ (全試行の空応答と
    timeout)。非ゼロ終了と PATH に無いは即座に返るので、止める理由にならない。
    ただし非ゼロ終了も `errored` として summary には残す (数えないと、全滅した日も
    `failed` が 0 のまま見える)。quota 切れの非ゼロ終了だけは run の間に戻らない
    ので、1 回で開く。

    **黙って緑にしない** (#4793): 開いたときに GitHub Actions の warning
    annotation を 1 回出し、run の summary にも回数を残す。
    """

    def __init__(self, threshold: int = AGY_BREAKER_THRESHOLD):
        self.threshold = threshold
        self.consecutive_failures = 0
        self.tripped = False
        self.ok = 0
        self.failed = 0
        self.errored = 0
        self.skipped = 0

    def allow(self) -> bool:
        if self.tripped:
            self.skipped += 1
            return False
        return True

    def record_ok(self) -> None:
        self.ok += 1
        self.consecutive_failures = 0

    def record_failure(self, reason: str) -> None:
        self.failed += 1
        self.consecutive_failures += 1
        if not self.tripped and self.consecutive_failures >= self.threshold:
            self._trip(
                f"agy が {self.consecutive_failures} 商品連続で何も返さなかったため、"
                f"この run の残りでは antigravity レーンを止めます (直近: {reason})"
            )

    def record_error(self, detail: str) -> None:
        """非ゼロ終了。連続失敗には数えないが、quota 切れなら即座に開く。"""
        self.errored += 1
        if not self.tripped and _AGY_QUOTA_RE.search(detail or ""):
            self._trip(
                "agy の quota が切れているため、この run の残りでは antigravity "
                f"レーンを止めます (直近: {(detail or '').strip()[:120]})"
            )
        elif not self.tripped and _AGY_MODEL_GONE_RE.search(detail or ""):
            self._trip(
                "agy がピンしたモデル名を知らないため (モデルの入れ替え。`agy models` で"
                "今の名前を確かめて DEFAULT_ANTIGRAVITY_MODEL / ANTIGRAVITY_MODEL を直す)、"
                "この run の残りでは antigravity レーンを止めます "
                f"(直近: {(detail or '').strip()[:120]})"
            )

    def _trip(self, msg: str) -> None:
        self.tripped = True
        logger.warning(msg)
        print(f"::warning title=agy circuit breaker::{msg}", flush=True)

    def summary(self) -> dict:
        return {
            "ok": self.ok, "failed": self.failed, "errored": self.errored,
            "skipped_by_breaker": self.skipped, "tripped": self.tripped,
        }


def gather_antigravity(
    product_name: str, brand: str, *, timeout_s: int = ANTIGRAVITY_TIMEOUT_S,
    model: str | None = None, sleeper=time.sleep,
    session: requests.Session | None = None,
    breaker: AgyCircuitBreaker | None = None,
    timing: TimingTracker | None = None,
    matcher: ProductPageMatcher | None = None,
) -> list[dict]:
    """Antigravity CLI (`agy`) をヘッドレス実行し、Web 検索に基づく口コミ要約を取得する。

    認証はファイルベース (K8 の WSL2 ホスト側で owner が事前に手動ブラウザ認証を
    完了済み) で完結するため api_key 引数は無い。`agy` が PATH に無い・timeout・
    非ゼロ終了はいずれも warning ログ + 空リストで skip し、他レーンを止めない
    (gather_threads / gather_third_party と同じ graceful-skip 設計)。

    **空応答だけはリトライする** (#6578 の実測):
    agy は exit 0 かつ `status: SUCCESS` のまま最終テキストを返さないことがある。
    エージェント CLI なのでターンは「ツールを呼ばなくなったら終了」で、検索の
    往復が伸びた回に最終メッセージを出さずに終わる経路があるらしい。実行時間は
    その variant の成功時平均より一貫して長かった。
    これを skip で握ると **レーンは緑のまま体験談だけが入って来ない**。失敗が
    集中した商品では既定モデルで 8 回中 6 回この経路に落ちていた。

    リトライを空応答に限るのは、それが実測した失敗モードだから。timeout は
    1 回 120s を積み増すだけで costly、非ゼロ終了は認証・PATH 等リトライで
    直らない類が主なので、どちらも従来どおり 1 回で諦める。

    `breaker` を渡すと、空応答と timeout を商品単位で数え、連続したら以降の
    呼び出しを subprocess を起こさずに skip する (AgyCircuitBreaker)。quota 切れの
    非ゼロ終了は 1 回で同じく止める。

    `matcher` を渡すと、出典のページを商品名・型番と突き合わせ、確かめられた出典の行だけを
    残す。1 行も残らなければ [] を返す (agy は応答しているので breaker には ok と記録する)。
    """
    if breaker is not None and not breaker.allow():
        return []
    prompt = build_antigravity_prompt(product_name, brand)
    if model is None:
        model = os.environ.get("ANTIGRAVITY_MODEL", DEFAULT_ANTIGRAVITY_MODEL)
    argv = build_antigravity_argv(prompt, model)

    # 本番 (K8 の Linux ワーカー) では dbus-run-session 経由で叩く。手元検証用の
    # Windows には dbus-run-session が無いので直接叩きにフォールバックする
    # (draft_sns_reply.call_agy と同じ形)。
    cmds = [["dbus-run-session", "--", *argv], argv]

    attempts = _MAX_EXTRA_RETRIES + 1
    for attempt in range(1, attempts + 1):
        result = None
        try:
            with _timed(timing, "agy"):
                for cmd in cmds:
                    try:
                        result = subprocess.run(
                            cmd, capture_output=True, text=True,
                            timeout=timeout_s, encoding="utf-8",
                        )
                        break
                    except FileNotFoundError:
                        continue
            if result is None:
                logger.warning("agy (Antigravity CLI) が見つかりません — antigravity skip")
                return []
        except subprocess.TimeoutExpired:
            logger.warning("agy 呼び出しが timeout (%ds) — antigravity skip", timeout_s)
            if breaker is not None:
                breaker.record_failure(f"timeout {timeout_s}s")
            return []

        if result.returncode != 0:
            detail = (result.stderr or "")[:200]
            logger.warning(
                "agy 呼び出しが非ゼロ終了 (code %s): %s — antigravity skip",
                result.returncode, detail,
            )
            if breaker is not None:
                breaker.record_error(result.stderr or "")
            return []

        text = (result.stdout or "").strip()
        if text:
            if attempt > 1:
                logger.info("agy が %d 回目の試行で応答 (model=%s)", attempt, model)
            if breaker is not None:
                breaker.record_ok()
            sources = _resolve_sources(text, session=session, timing=timing, matcher=matcher)
            if matcher is not None:
                text = keep_sourced_lines(text, set(sources))
                if not strip_urls(text).strip():
                    logger.warning("%s: 商品を確かめられた出典が無い — agy の素材を捨てる", product_name)
                    return []
            return [{
                # gemma に渡すのは日本語の本文だけでよい。grounding redirect の
                # URL は 1 本 300 字超あり、残すと入力の大半が URL になる。
                "text": strip_urls(text).strip()[:MAX_CANDIDATE_TEXT_LEN],
                "source_type": "antigravity",
                # このレーンは複数の出典から合成した要約なので、行ごとの帰属を
                # 名乗れない。**偽の精度を持たせない**ために source_url は空のまま
                # にし、出典は集合として source_urls に持つ (usable_as は
                # paraphrase なので短引用の出典表示には使われない)。
                "source_url": "",
                "source_urls": list(dict.fromkeys(sources.values())),
            }]

        if attempt < attempts:
            logger.warning(
                "agy から空応答 (attempt %d/%d, model=%s) — リトライ",
                attempt, attempts, model,
            )
            with _timed(timing, "agy"):
                sleeper(_RETRY_SLEEP_SECONDS)

    # stderr を残す。exit 0 の空応答でも agy は理由を stderr に書くことがあり
    # (「tool が auto-deny された」等)、これが無いと run ログから原因を辿れない。
    detail = (result.stderr or "").strip()[:200] if result is not None else ""
    logger.warning(
        "agy が %d 回とも空応答 (model=%s) — antigravity skip%s",
        attempts, model, f": {detail}" if detail else "",
    )
    if breaker is not None:
        breaker.record_failure(detail or "空応答")
    return []


def gather_third_party(
    asin: str, *, base: pathlib.Path = PER_ASIN_DIR,
    session: requests.Session | None = None,
    timing: TimingTracker | None = None,
) -> list[dict]:
    session = session or requests.Session()
    urls: list[tuple[str, str]] = []  # (url, source_type)

    tp = _load(base / asin / "third_party_sources.json")
    if isinstance(tp, dict):
        for s in tp.get("sources", []) or []:
            if isinstance(s, dict) and isinstance(s.get("url"), str) and s["url"]:
                # #5490 案B: 検索結果ページを fetch しても体験談は取れない。収集側は
                # 塞いだが、それ以前の行が store に残っている (2026-08-20 実測 498 行)。
                # 外部への無駄なリクエストにもなるのでここで落とす。
                if is_search_result_url(s["url"]):
                    continue
                urls.append((s["url"], "blog"))

    news = _load(base / asin / "news.json")
    for it in _items(news):
        if isinstance(it, dict) and isinstance(it.get("url"), str) and it["url"]:
            urls.append((it["url"], "news"))

    out: list[dict] = []
    for url, source_type in urls:
        try:
            with _timed(timing, "http"):
                resp = session.get(url, headers={"User-Agent": HONEST_UA}, timeout=REQUEST_TIMEOUT)
            resp.raise_for_status()
        except requests.RequestException as e:
            logger.warning("third_party fetch failed for %s: %s — skip", url, e)
            continue
        text = _html_to_text(resp.text)
        if not text:
            continue
        out.append({
            "text": text[:MAX_CANDIDATE_TEXT_LEN],
            "source_type": source_type,
            "source_url": url,
        })
    return out


def gather_threads(
    product_name: str, *, token: str | None = None,
    session: requests.Session | None = None,
    timing: TimingTracker | None = None,
) -> list[dict]:
    token = token if token is not None else os.environ.get("THREADS_ACCESS_TOKEN", "").strip()
    if not token:
        logger.warning("THREADS_ACCESS_TOKEN 未設定 — threads skip")
        return []
    session = session or requests.Session()
    try:
        with _timed(timing, "http"):
            resp = session.get(
                THREADS_ENDPOINT,
                params={
                    "q": product_name,
                    "media_type": "TEXT",
                    "fields": "id,text,permalink,timestamp",
                    "access_token": token,
                },
                timeout=REQUEST_TIMEOUT,
            )
        if resp.status_code in (400, 401, 403):
            # レスポンス本文 (Meta のエラー JSON は {"error": {"message": ...}} 形式で
            # token 自体は含まない) を先頭 200 字だけログに出し、権限不足の原因
            # (threads_keyword_search 未承認 / scope 不足等) を切り分けやすくする。
            detail = (resp.text or "")[:200]
            logger.warning(
                "Threads keyword_search permission/auth error (HTTP %s): %s — skip",
                resp.status_code, detail,
            )
            return []
        resp.raise_for_status()
        payload = resp.json()
    except requests.RequestException as e:
        logger.warning("Threads keyword_search call failed: %s — skip", e)
        return []
    except ValueError as e:
        logger.warning("Threads keyword_search response not JSON: %s — skip", e)
        return []

    out: list[dict] = []
    for item in (payload.get("data") or []) if isinstance(payload, dict) else []:
        if not isinstance(item, dict):
            continue
        text = item.get("text")
        if not isinstance(text, str) or not text.strip():
            continue
        out.append({
            "text": text.strip()[:MAX_CANDIDATE_TEXT_LEN],
            "source_type": "threads",
            "source_url": item.get("permalink") or "",
        })
    return out


def gather_youtube_opportunistic(
    asin: str, *, base: pathlib.Path = PER_ASIN_DIR,
    timing: TimingTracker | None = None,
) -> list[dict]:
    yt = _load(base / asin / "youtube.json")
    items = video_rejects.drop_rejected(asin, exclude_title_only(_items(yt)))
    if not items:
        return []
    try:
        from youtube_transcript_api import YouTubeTranscriptApi  # type: ignore
    except ImportError:
        logger.warning("youtube-transcript-api 未インストール — youtube skip")
        return []
    # 1.x はインスタンスの fetch() (旧 staticmethod の get_transcript は 1.2.0 で
    # 削除)。API が合わないときは下の except に全動画が「字幕無し」として
    # 吸われて黙って 0 件になるので、ここで 1 回だけ明示して抜ける (amazon-home-ops#190)。
    try:
        fetch = YouTubeTranscriptApi().fetch
    except Exception as e:  # noqa: BLE001
        logger.warning("youtube-transcript-api の API が想定と違う (%s) — youtube skip", e)
        return []

    out: list[dict] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        video_url = it.get("url")
        if not isinstance(video_url, str):
            continue
        m = _YT_ID_RE.search(video_url)
        if not m:
            continue
        video_id = m.group(1)
        try:
            with _timed(timing, "http"):
                # 日本語字幕だけ (手動 → 自動生成の順に ja を探す)。en を許すと
                # "[Music] enjoy ..." のような中身の薄い英語の自動字幕が体験談の
                # 候補に混ざっていた (amazon-home-ops#190 の検証 run)。
                segments = fetch(video_id, languages=["ja"])
        except Exception as e:  # noqa: BLE001 — 字幕無し等は 1 件失敗として skip
            # 例外の本文は字幕言語の一覧まで含めて 1 件で数十行になるので、
            # 種類名 (NoTranscriptFound / TranscriptsDisabled / RequestBlocked 等) だけ出す。
            logger.warning("youtube transcript unavailable for %s: %s — skip",
                           video_id, type(e).__name__)
            continue
        text = " ".join(
            t for t in (getattr(seg, "text", None) for seg in segments) if isinstance(t, str)
        )
        if not text.strip():
            continue
        out.append({
            "text": text.strip()[:MAX_CANDIDATE_TEXT_LEN],
            "source_type": "youtube",
            "source_url": video_url,
        })
    return out


def _yahoo_rating_stats(reviews: list[dict]) -> dict:
    ratings = [
        r.get("rating") for r in reviews
        if isinstance(r, dict) and isinstance(r.get("rating"), (int, float))
    ]
    if not ratings:
        return {"count": 0, "average": 0.0, "distribution": {}}
    distribution: dict[str, int] = {}
    for r in ratings:
        key = str(int(r))
        distribution[key] = distribution.get(key, 0) + 1
    return {
        "count": len(ratings),
        "average": round(sum(ratings) / len(ratings), 2),
        "distribution": distribution,
    }


def gather_yahoo_aggregate(
    asin: str, *, raw_dir: pathlib.Path | None = None, max_reviews: int = 10,
) -> tuple[list[dict], dict]:
    """EXPERIENCE_RAW_DIR/<ASIN>.json (crawl_yahoo_reviews.py の出力) を読む。
    無ければ ([], 空 rating_stats) を返す。生レビュー本文は gemma への入力にのみ使う。

    返す candidate は **最大 1 個** (max_reviews 件のレビューをまとめたもの)。
    1 レビュー 1 candidate ではない — 理由は下のコメント (#6602 P1)。

    rating_stats は **api_review (itemSearch v3 の rate/count 確定値) 優先**。
    distribution はクロールで取れたレビュー本文がある場合のみ機械集計で補う
    (API は分布を返さない)。api_review が無い旧形式は本文集計にフォールバック。"""
    raw_dir = raw_dir or pathlib.Path(
        os.environ.get("EXPERIENCE_RAW_DIR", str(DEFAULT_EXPERIENCE_RAW_DIR))
    )
    data = _load(raw_dir / f"{asin}.json")
    if not isinstance(data, dict):
        return [], {"count": 0, "average": 0.0, "distribution": {}}
    reviews = data.get("reviews")
    reviews = reviews if isinstance(reviews, list) else []

    api_review = data.get("api_review")
    if isinstance(api_review, dict) and isinstance(api_review.get("count"), (int, float)):
        rating_stats = {
            "count": int(api_review.get("count") or 0),
            "average": round(float(api_review.get("rate") or 0.0), 2),
            "distribution": _yahoo_rating_stats(reviews)["distribution"],
        }
    else:
        rating_stats = _yahoo_rating_stats(reviews)

    # **レビューは 1 つの candidate にまとめて gemma に渡す** (#6602 P1)。
    #
    # 以前は 1 レビュー = 1 candidate = gemma 1 コールだった。source_type が
    # `yahoo_review_aggregate`、usable_as が `paraphrase` と「集合として扱う」
    # 宣言をしているのに、実装だけ per-review だった。
    #
    # 2026-09-06 の実測 (4 ASIN x 10 レビュー、gemma 実機):
    #
    #   variant       calls  秒/ASIN  snip/ASIN  不満の割合
    #   per_review     10.0    111.3       13.5   7% (4/54)
    #   batched         1.0     29.0        3.8  20% (3/15)
    #
    # 速さだけでなく **素材の質が変わる**。Yahoo のレビューは 97% が 4 星以上
    # (実測 141 件: 5 星 107 / 4 星 30 / 3 星 3 / 2 星 1) なので、1 件ずつ見せると
    # 賞賛レビューからは賞賛しか出ない。per_review は 4 ASIN 中 3 ASIN で不満を
    # 1 件も拾えなかった。まとめて見せると gemma が少数派の不満を拾える
    # (batched は 4 ASIN すべてで拾った)。#3203 の凡庸化対策として、
    # まとめる方が正しい向き。
    #
    # 副次的に 23-experience-mining の timeout も解ける (5.6 分/ASIN ->
    # 約 1.9 分/ASIN)。ただし**速さは選定理由ではなく結果**。
    picked: list[str] = []
    for r in reviews[:max_reviews]:
        if not isinstance(r, dict):
            continue
        parts = [str(r.get(k, "")).strip() for k in ("title", "body") if r.get(k)]
        text = "\n".join(p for p in parts if p)
        if text:
            picked.append(text)
    if not picked:
        return [], rating_stats

    # 長いレビューが数件あるだけで後続が切り捨てられると、**まとめた意味が
    # 消える** (賞賛の長文だけ残って少数派の不満が落ちる)。1 件あたりの枠を
    # 決めてから連結する。
    per_review_budget = max(200, MAX_CANDIDATE_TEXT_LEN // len(picked))
    joined = "\n\n".join("- " + t[:per_review_budget] for t in picked)

    return [{
        "text": joined[:MAX_CANDIDATE_TEXT_LEN],
        "source_type": "yahoo_review_aggregate",
        "source_url": "",
    }], rating_stats


# --------------------------------------------------------------------------
# gemma 抽出・検証
# --------------------------------------------------------------------------

def extract_snippets(
    candidate: dict, product_name: str, brand: str,
    ollama_url: str, model: str, session: requests.Session,
    sleeper=time.sleep,
    num_ctx: int = DEFAULT_NUM_CTX,
    timing: TimingTracker | None = None,
) -> list[dict]:
    """1 candidate 分を gemma に投げ、entailment 通過分の snippet 群を返す。
    失敗時は空リスト (1 件の失敗で全体を止めない)。"""
    text = candidate.get("text", "")
    if not text.strip():
        return []
    url = f"{ollama_url.rstrip('/')}/api/generate"
    prompt = EXTRACTION_PROMPT_TEMPLATE.format(product_name=product_name, brand=brand, text=text)
    body = {
        "model": model,
        "prompt": prompt,
        "stream": False,
        "think": False,
        "format": "json",
        "keep_alive": "30m",
        "options": {"temperature": 0, "num_ctx": num_ctx},
    }

    attempts = _MAX_EXTRA_RETRIES + 1
    for attempt in range(1, attempts + 1):
        try:
            with _timed(timing, "gemma"):
                resp = session.post(url, json=body, timeout=GEMMA_REQUEST_TIMEOUT)
                resp.raise_for_status()
                payload = resp.json()
            if timing is not None:
                timing.record_gemma_response(payload)
            raw = payload.get("response") if isinstance(payload, dict) else None
            if not isinstance(raw, str) or not raw.strip():
                raise ValueError("empty /api/generate response")
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                raise ValueError("extraction response is not a JSON object")
            break
        except (requests.RequestException, ValueError, json.JSONDecodeError) as e:
            if attempt < attempts:
                logger.warning("extraction call failed (attempt %d/%d): %s", attempt, attempts, e)
                with _timed(timing, "gemma"):
                    sleeper(_RETRY_SLEEP_SECONDS)
            else:
                logger.error("extraction call failed after %d attempt(s): %s", attempts, e)
                return []
    else:  # pragma: no cover — for/else 到達しない防御
        return []

    if not parsed.get("entailed"):
        return []
    raw_snippets = parsed.get("snippets")
    if not isinstance(raw_snippets, list):
        return []

    usable_as = _USABLE_AS_MAP.get(candidate.get("source_type", ""), "quote")
    out: list[dict] = []
    for s in raw_snippets:
        if not isinstance(s, dict):
            continue
        aspect = s.get("aspect")
        text_out = s.get("text")
        if not isinstance(aspect, str) or not isinstance(text_out, str) or not text_out.strip():
            continue
        out.append({
            "aspect": aspect,
            "text": text_out.strip(),
            "source_type": candidate.get("source_type", ""),
            "source_url": candidate.get("source_url", ""),
            # 集合としての出典 (antigravity レーンのみ非空)。監査と、自社記事を
            # 引いていないかの検出に使う (#6588)
            "source_urls": candidate.get("source_urls", []),
            "usable_as": usable_as,
            "confidence": s.get("confidence") if s.get("confidence") in ("high", "medium", "low") else "medium",
        })
    return out


def mark_other_product(
    snippets: list[dict], title: str, *,
    ollama_url: str, model: str, session: requests.Session,
    num_ctx: int = DEFAULT_NUM_CTX, timing: TimingTracker | None = None,
) -> list[dict]:
    """別の商品の話だけをした snippet に `about_other` を付けた写しを返す (navi-brain#308)。

    消さずに印だけ付け、読む側 (experience_rejects) が外す。誤って付いた印を後から
    見直せるようにするため。呼び出しに失敗したら印を付けない (素材を減らさない)。"""
    if not snippets:
        return snippets

    def _ask(prompt: str) -> dict:
        with _timed(timing, "gemma"):
            resp = session.post(f"{ollama_url.rstrip('/')}/api/generate", timeout=GEMMA_REQUEST_TIMEOUT, json={
                "model": model, "prompt": prompt, "stream": False, "think": False, "format": "json",
                "keep_alive": "30m", "options": {"temperature": 0, "num_ctx": num_ctx},
            })
            resp.raise_for_status()
            payload = resp.json()
        if timing is not None:
            timing.record_gemma_response(payload)
        return json.loads(payload["response"])

    try:
        rows = _ask(OTHER_PRODUCT_PROMPT_TEMPLATE.format(
            title=title, numbered="\n".join(f"{i}. {s['text']}" for i, s in enumerate(snippets, 1)),
        )).get("other") or []  # 該当なしは {} で返ることがある
        suspects = {
            int(r["no"]): str(r.get("product") or "").strip() or "別の商品"
            for r in rows if isinstance(r, dict) and str(r.get("no")).isdigit()
        }
    except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError) as e:
        logger.warning("別の商品の話の見直しに失敗。印なしで続ける: %s", e)
        return snippets

    out = []
    for i, s in enumerate(snippets, 1):
        if i in suspects:
            try:
                verdict = _ask(OTHER_PRODUCT_CONFIRM_TEMPLATE.format(
                    title=title, text=s["text"], other=suspects[i])).get("verdict")
            except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError) as e:
                logger.warning("別の商品の話の確認に失敗。この文は印なし: %s", e)
                verdict = None
            if verdict == "different":
                s = {**s, "about_other": suspects[i]}
        out.append(s)
    return out


# --------------------------------------------------------------------------
# 実行本体
# --------------------------------------------------------------------------

def mine_asin(
    asin: str, *,
    base: pathlib.Path = PER_ASIN_DIR,
    ollama_url: str = DEFAULT_OLLAMA_URL,
    model: str = DEFAULT_EXPERIENCE_MODEL,
    session: requests.Session | None = None,
    sleeper=time.sleep,
    num_ctx: int = DEFAULT_NUM_CTX,
    agy_breaker: AgyCircuitBreaker | None = None,
    timing: TimingTracker | None = None,
    agy_candidates: list[dict] | None = None,
    agy_fallback: Callable[[], list[dict]] | None = None,
) -> dict | None:
    """1 ASIN 分の候補収集 + gemma 抽出を行い、experience.json payload を返す
    (snippets 0 件なら None)。

    `agy_candidates` を渡すと agy を呼ばずにそれを使う。`agy_fallback` を渡すと、
    他のソースから 1 件も抽出できなかったときだけそれを呼ぶ (amazon-home-ops#459)。"""
    session = session or requests.Session()
    title, product_name, brand = resolve_product_identity(asin, base)
    if not title:
        logger.warning("%s: amazon item not found — skip", asin)
        return None

    candidates: list[dict] = []
    if agy_candidates is None and agy_fallback is None:
        agy_candidates = gather_antigravity(
            product_name, brand, session=session, breaker=agy_breaker, timing=timing,
        )
    candidates += agy_candidates or []
    candidates += gather_third_party(asin, base=base, session=session, timing=timing)
    candidates += gather_threads(product_name, session=session, timing=timing)
    candidates += gather_youtube_opportunistic(asin, base=base, timing=timing)
    yahoo_candidates, rating_stats = gather_yahoo_aggregate(asin)
    candidates += yahoo_candidates

    def _extract(cands: list[dict]) -> list[dict]:
        found: list[dict] = []
        for c in cands:
            found += extract_snippets(
                c, product_name, brand, ollama_url, model, session, sleeper, num_ctx, timing=timing,
            )
        return found

    snippets = _extract(candidates)
    if not snippets and agy_fallback is not None:
        snippets = _extract(agy_fallback())

    if not snippets:
        return None
    snippets = mark_other_product(
        snippets, title, ollama_url=ollama_url, model=model, session=session,
        num_ctx=num_ctx, timing=timing,
    )

    return {
        "asin": asin,
        "generated_at": _now_iso(),
        "model": model,
        "snippets": snippets,
        "rating_stats": {"yahoo": rating_stats},
    }


def write_experience(asin: str, payload: dict, base: pathlib.Path = PER_ASIN_DIR) -> pathlib.Path:
    out_path = base / asin / OUT_NAME
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return out_path


REASON_LABELS = {
    "explicit": "明示指定",
    "never": "未処理",
    "agy_degraded": "agy 抜きで書いた回の取り直し",
    "agy_no_yield": "agy 停止で 0 件だった回の取り直し",
    "agy_retry_wait": "agy 停止分・取り直し待ち (skip)",
    "no_yield_retry": "前回 0 件・期限切れで再試行",
    "stale": "期限切れ",
    "fresh": "新しい (skip)",
    "no_yield_recent": "最近 0 件だった (skip)",
}


def _step_summary(lines: list[str]) -> None:
    """GitHub Actions の Job Summary に追記する。

    ledger は K8 の volume にあり母艦から読めないので、**状況を見る窓はここ**。
    末尾にまとめて書くと step timeout で打ち切られた回に何も残らないため、
    選定時・ASIN ごと・終了時に分けて追記する。
    """
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    except OSError as e:
        logger.warning("Job Summary に書けませんでした: %s", e)


def report_selection(report: dict) -> None:
    counts = report.get("counts", {})
    total = report.get("candidates", 0)
    fresh = counts.get("fresh", 0)
    logger.info("選定: %s", json.dumps(
        {k: v for k, v in report.items() if k != "selected"}, ensure_ascii=False))
    lines = [
        "## 体験談マイニング — 対象選定",
        "",
        f"候補 **{total}** 件のうち、新しい experience.json があるのは **{fresh}** 件"
        f" ({fresh / total * 100:.0f}%)。ledger {report.get('ledger_entries', 0)} 件。" if total else
        "候補 0 件。",
        "",
        "| 区分 | 件数 |",
        "|---|---:|",
    ]
    for key in (*REASON_ORDER, *SKIP_REASONS):
        if key in counts:
            lines.append(f"| {REASON_LABELS[key]} | {counts[key]} |")
    backlog = report.get("backlog_remaining")
    limit = report.get("limit")
    selected = report.get("selected", [])
    by_reason: dict[str, int] = {}
    for s in selected:
        by_reason[s["reason"]] = by_reason.get(s["reason"], 0) + 1
    retry_total = sum(counts.get(r, 0) for r in AGY_RETRY_REASONS)
    retry_selected = sum(by_reason.get(r, 0) for r in AGY_RETRY_REASONS)
    if backlog is not None and limit:
        # agy 停止分の取り直しは limit より少ない上限で減るので、長い方を取る
        eta_runs = max(
            -(-backlog // limit) if backlog > 0 else 0,  # ceil
            -(-(retry_total - retry_selected) // min(limit, AGY_RETRY_PER_RUN)),
        )
        lines += [
            "",
            f"今回選ばれなかった未処理・再採掘対象は残り **{backlog}** 件。"
            f" 1 run {limit} 件のペースだと最短 **{eta_runs} run** ぶん"
            "(新着記事の増加分は含まない下限。#6602)。",
        ]
    if retry_total:
        lines += [
            "",
            f"agy 停止分の取り直し: 対象 **{retry_total}** 件のうち今回 **{retry_selected}** 件"
            f" (1 run {AGY_RETRY_PER_RUN} 件まで)。",
        ]
    lines += [
        "",
        f"今回掘る: **{len(selected)}** 件 ("
        + ", ".join(f"{REASON_LABELS[r]} {n}" for r, n in by_reason.items()) + ")"
        if selected else "今回掘る対象はありません (全件が新しい)。",
        "",
        "| ASIN | 選定理由 | 結果 | snippets | agy |",
        "|---|---|---|---:|---|",
    ]
    _step_summary(lines)


def _snippet_count(path: pathlib.Path) -> int:
    data = _load(path)
    # 別の商品の話と確かめた文は数えない (残すと、掘り直した正しい素材が件数で負ける。navi-brain#308)
    data = drop_rejected(path.parent.name, data)
    snippets = data.get("snippets") if isinstance(data, dict) else None
    return len(snippets) if isinstance(snippets, list) else 0


def _agy_outcome(before: dict, after: dict) -> str:
    for key, label in (
        ("ok", "ok"), ("failed", "failed"), ("errored", "errored"),
        ("skipped_by_breaker", "breaker"),
    ):
        if after[key] > before[key]:
            return label
    return "unavailable"


def agy_product_name(title: str, product_name: str, matcher: ProductPageMatcher) -> str:
    """agy に調べてもらう商品名。

    product_name は楽天の検索用に先頭の 2〜4 語へ縮めた名前で、肝心の名前が落ちることがある
    (「壽屋 トランスフォーマー フレンジー …」→「壽屋 トランスフォーマー アクションフィギュア」)。
    それだけでは商品が決まらないときは、元の商品名を渡す。決まるときは今までの名前のまま。
    """
    if matcher.matches(product_name):
        return product_name
    name = " ".join(re.sub(r"【[^】]*】|[|｜]", " ", title).split())
    if len(name) > AGY_NAME_MAX_CHARS:
        # 語の途中では切らない。ただし空白が先頭の近くにしか無い題は、そこで切ると名前が残らない
        space = name.rfind(" ", AGY_NAME_MAX_CHARS // 2, AGY_NAME_MAX_CHARS + 1)
        name = name[:space if space > 0 else AGY_NAME_MAX_CHARS]
    # 短い名前にあった語 (題の後ろにある型番など) が切り落とされていたら足す
    return " ".join([name, *(w for w in product_name.split() if w not in name)]).strip()


def _page_matcher(asin: str, base: pathlib.Path, title: str, brand: str, catalog: Catalog) -> ProductPageMatcher:
    data = _load(base / asin / "amazon.json")
    item = data.get("item") or data if isinstance(data, dict) else {}
    item = item if isinstance(item, dict) else {}
    # brand は表記をそろえた名前 (壽屋 → コトブキヤ)。題にある元の表記も渡す
    return ProductPageMatcher(
        title, catalog, jan=str(item.get("jan_code") or ""), brands=(brand, str(item.get("brand") or "")))


def _call_agy(
    asin: str, *, base: pathlib.Path, session: requests.Session,
    breaker: AgyCircuitBreaker, timing: TimingTracker,
    catalog: Callable[[], Catalog] | None = None,
) -> tuple[list[dict], str]:
    """1 ASIN 分の agy を回し、(candidates, ledger 用の結果) を返す。

    結果が "ok" で candidates が空なら、agy は応答したが出典を確かめられなかった回。
    「agy が止まっていた」には数えない (数えると 7 日ごとに呼び直して枠を使う)。
    """
    before = breaker.summary()
    title, product_name, brand = resolve_product_identity(asin, base)
    candidates = []
    if title:
        matcher = _page_matcher(asin, base, title, brand, catalog()) if catalog else None
        if matcher is not None:
            product_name = agy_product_name(title, product_name, matcher)
        candidates = gather_antigravity(
            product_name, brand, session=session, breaker=breaker, timing=timing, matcher=matcher)
    return candidates, _agy_outcome(before, breaker.summary())


def run(
    targets: list[str], *,
    base: pathlib.Path = PER_ASIN_DIR,
    ollama_url: str = DEFAULT_OLLAMA_URL,
    model: str = DEFAULT_EXPERIENCE_MODEL,
    dry_run: bool = False,
    num_ctx: int = DEFAULT_NUM_CTX,
    ledger_path: pathlib.Path | None = None,
    ledger: dict | None = None,
    reasons: dict[str, str] | None = None,
) -> dict:
    session, dead_hosts = make_session(ollama_url)
    agy_breaker = AgyCircuitBreaker()
    ledger = ledger if ledger is not None else {}
    reasons = reasons or {}
    written = 0
    skipped = 0
    kept = 0
    agy_not_needed = 0
    agy_unsourced = 0
    # 全商品名を読むのは、agy を最初に呼ぶときの 1 回だけ
    catalog = functools.lru_cache(maxsize=1)(lambda: Catalog(load_catalog_titles(base)))
    timing = TimingTracker()
    loop_elapsed_s = 0.0

    # agy は「他のソースで 0 件」と分かってから呼ぶ (amazon-home-ops#459)。次の ASIN の
    # agy を先読みして gemma と重ねる形 (#7952) は、要るか分かる前に枠を使うのでやめた。
    # 直列でも、呼ぶのは半分ほどなので 1 件の所要は大きく変わらない見込み。
    for asin in targets:
        if dry_run:
            logger.info("[dry-run] would mine %s", asin)
            continue
        asin_start = time.monotonic()
        agy = AGY_NOT_NEEDED
        unsourced = False

        def _agy(a: str = asin) -> list[dict]:
            nonlocal agy, unsourced
            found, agy = _call_agy(
                a, base=base, session=session, breaker=agy_breaker, timing=timing, catalog=catalog)
            unsourced = agy == "ok" and not found
            return found

        # agy 抜きで書いた分の取り直しは、素材を増やすためのもの。先に agy を呼び、
        # まだ止まっていれば掘らず、掘っても snippet が減るなら既存を残す
        exp_path = base / asin / OUT_NAME
        had_exp = exp_path.exists()
        retry = had_exp and reasons.get(asin) == "agy_degraded"
        mine_kw: dict[str, Any] = {
            "base": base, "ollama_url": ollama_url, "model": model, "session": session,
            "num_ctx": num_ctx, "agy_breaker": agy_breaker, "timing": timing,
        }
        payload = None
        if retry:
            agy_candidates = _agy()
            if agy == "ok":
                payload = mine_asin(asin, agy_candidates=agy_candidates, **mine_kw)
        else:
            payload = mine_asin(asin, agy_fallback=_agy, **mine_kw)
            if payload is None and agy == AGY_NOT_NEEDED and not had_exp:
                # 商品情報が無く、agy まで進まなかった。ファイルがある場合は agy の停止と
                # 区別するため not_needed のまま (下で kept になる)
                agy = "unavailable"
        loop_elapsed_s += time.monotonic() - asin_start
        n = len(drop_rejected(asin, payload)["snippets"]) if payload else 0
        # 期限切れの掘り直しも、agy を呼ばなかったせいで素材が減るなら既存を残す
        keep_existing = retry or (had_exp and agy == AGY_NOT_NEEDED)
        if keep_existing and payload is not None and n < _snippet_count(exp_path):
            payload = None
        if agy == AGY_NOT_NEEDED:
            agy_not_needed += 1
        agy_unsourced += unsourced
        if payload is not None:
            out_path = write_experience(asin, payload, base=base)
            written += 1
            result_label = "書けた"
            logger.info("%s: wrote %s (%d snippets)", asin, out_path, n)
        elif keep_existing:
            kept += 1
            result_label = "既存を残した"
            logger.info("%s: agy=%s, %d snippets — keep existing %s", asin, agy, n, OUT_NAME)
        else:
            skipped += 1
            result_label = "0 件"
            logger.info("%s: 0 snippets — not written", asin)

        # 1 件ごとに保存する。step timeout で打ち切られても、そこまでの試行は残る
        prev = ledger.get(asin) if isinstance(ledger.get(asin), dict) else None
        entry = {"last_attempt": _now_iso(), "written": payload is not None,
                 "snippets": n, "agy": agy}
        if unsourced:
            entry["agy_unsourced"] = True
        if payload is None and had_exp:
            # ファイルは前のまま。agy が止まっていた回は degraded の印を付け、7 日待って
            # 取り直す。期限切れの掘り直し (前回は agy が効いていた) もここに入る。印が無いと
            # stale のまま毎 run 選ばれる
            if _agy_down(entry):
                entry["degraded"] = True
            else:
                # 期限切れで 0 件だった回も含む。印が無いと毎 run 選ばれて agy を呼び続ける
                entry["kept"] = True
        ledger[asin] = entry
        if ledger_path is not None:
            try:
                save_ledger(ledger_path, ledger)
            except OSError as e:
                logger.warning("マイニング ledger を保存できませんでした: %s", e)
        _step_summary([
            f"| {asin} | {REASON_LABELS.get(reasons.get(asin, ''), '-')} "
            f"| {result_label} | {n} | {agy}{' (出典を確かめられず捨てた)' if unsourced else ''} |"
        ])

    # #6602 P2: 区分別の所要 (観測のみ)。"other" は ASIN ループの壁時計時間から
    # 測れた区分を引いた残差。
    known_s = sum(timing.seconds[k] for k in ("agy", "gemma", "http"))
    timing.seconds["other"] = round(max(0.0, loop_elapsed_s - known_s), 3)
    timing_summary = timing.summary()
    timing_summary["wall_seconds"] = round(loop_elapsed_s, 3)
    summary = {
        "targets": len(targets), "written": written, "skipped": skipped, "kept": kept,
        "agy": agy_breaker.summary(),
        "agy_not_needed": agy_not_needed,
        "agy_unsourced": agy_unsourced,
        "dead_hosts": dead_hosts.summary(),
        "timing": timing_summary,
    }
    logger.info("done: %s", json.dumps(summary, ensure_ascii=False))
    if not dry_run:
        agy_s = summary["agy"]
        t = summary["timing"]
        sec = t["seconds"]
        wall_s = t["wall_seconds"] or 1.0
        gemma_calls = t["gemma_calls"] or 1
        _step_summary([
            "",
            f"**完了**: {len(targets)} 件中 {written} 件書けた / {skipped} 件は 0 件"
            + (f" / {kept} 件は既存を残した。" if kept else "。"),
            f"agy: ok {agy_s['ok']} / failed {agy_s['failed']} / 非ゼロ終了 {agy_s['errored']}"
            f" / breaker で skip "
            f"{agy_s['skipped_by_breaker']}" + (" — **breaker 作動**" if agy_s["tripped"] else "")
            + f" / 他の素材で足りて呼ばず {agy_not_needed}"
            f" / 出典を確かめられず捨てた {agy_unsourced}",
            f"timeout で止めたホスト: {', '.join(summary['dead_hosts']['hosts']) or 'なし'}"
            f" (送らずに済んだリクエスト {summary['dead_hosts']['skipped_requests']} 件)",
            "",
            "所要時間の内訳 (観測のみ、#6602 P2):",
            "",
            f"壁時計 {t['wall_seconds']:.1f}s (1 件 {t['wall_seconds'] / max(1, len(targets)):.1f}s)。",
            "",
            "| 区分 | 稼働秒 | 壁時計に対する割合 |",
            "|---|---:|---:|",
            f"| gemma | {sec['gemma']:.1f} | {sec['gemma'] / wall_s * 100:.0f}% |",
            f"| agy | {sec['agy']:.1f} | {sec['agy'] / wall_s * 100:.0f}% |",
            f"| http | {sec['http']:.1f} | {sec['http'] / wall_s * 100:.0f}% |",
            f"| other | {sec['other']:.1f} | {sec['other'] / wall_s * 100:.0f}% |",
            "",
            f"gemma 呼び出し {t['gemma_calls']} 回 (targets {len(targets)} 件中): "
            f"読込(prompt_eval) {t['gemma_prompt_eval_seconds']:.1f}s / "
            f"生成(eval) {t['gemma_eval_seconds']:.1f}s、"
            f"平均プロンプト長 {t['gemma_prompt_eval_count'] / gemma_calls:.0f} tokens/call、"
            f"平均生成長 {t['gemma_eval_count'] / gemma_calls:.0f} tokens/call。",
        ])
    return summary


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--asins", default="", help="対象 ASIN をカンマ区切りで明示指定")
    ap.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    ap.add_argument("--base", default=str(PER_ASIN_DIR))
    ap.add_argument("--ollama-url", default=os.environ.get("OLLAMA_HOST", DEFAULT_OLLAMA_URL))
    ap.add_argument("--model", default=os.environ.get("EXPERIENCE_MODEL", DEFAULT_EXPERIENCE_MODEL))
    ap.add_argument("--dry-run", action="store_true", help="出力せず stdout にサマリ")
    ap.add_argument("--num-ctx", type=int,
                     default=int(os.environ.get("OLLAMA_NUM_CTX", DEFAULT_NUM_CTX)),
                     help="amazon-navi-brain#39 Step 0-c: ollama num_ctx (未設定時は超過分を無言で切り詰める罠がある)")
    ap.add_argument("--ledger", default=None,
                    help=f"試行記録の置き場所 (既定 $EXPERIENCE_LEDGER か $EXPERIENCE_RAW_DIR/{LEDGER_NAME})")
    ap.add_argument("--remine-after-days", type=int, default=DEFAULT_REMINE_AFTER_DAYS,
                    help="#4841: experience.json がこの日数より古ければ再採掘の対象にする")
    args = ap.parse_args()

    asins = [a.strip() for a in args.asins.split(",") if a.strip()] or None
    base = pathlib.Path(args.base)
    ledger_path = pathlib.Path(args.ledger) if args.ledger else default_ledger_path()
    ledger = load_ledger(ledger_path)
    targets, report = select_mining_targets(
        limit=args.limit, asins=asins, base=base, ledger=ledger,
        remine_after_days=args.remine_after_days,
    )
    logger.info("対象 %d ASIN: %s", len(targets), targets)
    report_selection(report)

    run(
        targets,
        base=base,
        ollama_url=args.ollama_url,
        model=args.model,
        dry_run=args.dry_run,
        num_ctx=args.num_ctx,
        ledger_path=None if args.dry_run else ledger_path,
        ledger=ledger,
        reasons={s["asin"]: s.get("retry_as", s["reason"]) for s in report["selected"]},
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
