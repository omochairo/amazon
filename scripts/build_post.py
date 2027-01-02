"""Build Hugo post markdown from article JSON + enrichment + seo (おもちゃいろ v4).

For each ``data/articles/{slug}.json`` (excluding ``.enrichment.json`` /
``.seo.json`` / ``.quality.json`` siblings), merge the optional STAGE-2 and
STAGE-3 outputs and render ``hugo/content/posts/{slug}.md``.

Frontmatter is populated from STAGE-3 SEO data when available (optimized title /
meta description / jsonld / breadcrumbs), falling back to STAGE-1 fields.

Usage:
    python scripts/build_post.py
    python scripts/build_post.py --src data/articles/ --dst hugo/content/posts/
    python scripts/build_post.py --gate --min-score 70   # mark below-threshold as draft

``--min-score`` now requires ``--gate``: the article is scored in-place at render
time. The old path that read a ``<slug>.quality.json`` sidecar was retired in
#4826 (the sidecar was .gitignore'd and never existed in CI, so that path was
dead there anyway).
"""

from __future__ import annotations

import argparse
import copy
import functools
import json
import logging
import pathlib
import re
import unicodedata
import tomllib
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Optional

import frontmatter
import jinja2
import yaml

import article_format_log
import article_story
import asin_redirects
import no_search_pages
import market_prices
import faq_merge
import official_howto
import official_howto_format
import price_overlay
import rewrite_identity
import rewrite_queue
from product_image import amazon_image, load_amazon_item, resolve_product_image
import seo_title
import source_sites
import stock_status
import toy_type
import video_rejects
import where_to_buy_format
from brand_normalizer import _fold as _fold_brand_name
from brand_normalizer import name_variants as brand_name_variants
from brand_normalizer import normalize as normalize_brand
from brand_normalizer import display_name as brand_display_name
import page_scores
import no_score_items
import picture_book_guide
import price_box
import store_answer
import price_chart
import safety_words
import score_claims
import release_tense
from buy_offer_rules import (
    BUY_SITES as _BUY_SITES,
    amazon_stock_state,
    entry_is_direct as _buy_entry_is_direct,
    entry_is_priced as _buy_entry_is_priced,
    entry_out_of_stock as _buy_entry_out_of_stock,
    entry_price as _buy_entry_price,
)
from card_reason import card_reason
from age_semantics import (
    ADULT_AGE_MONTHS,
    age_is_estimate,
    article_age_text,
    faq_says_no_official_age,
    is_seasonal_decoration,
    override_age_label,
    months_label,
    override_age_months,
    override_age_source,
    seasonal_names,
)
import series_siblings
from candidate_priority import match_character
from build_feature_lists import PRICE_BANDS, parse_min_months
import amazon_specs
import build_category_hubs
import build_price_dashboard
import decide_panel
import maker_evidence
import family_games_page
import hidden_sentences
import indoor_play_page
import magnet_blocks_page
import ip_hubs
from fetch_amazon import get_secret
from filter_raw_per_asin import exclude_title_only
from score_per_asin_info import is_search_result_url
from score_calculator import (
    ScoreResult,
    calculate as calculate_score,
    compute_ivs_axes,
)
from term_slug import TermSlugMap

import sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from price_spark import (build_spark, empty_spark, parse_ts, ARTICLE_GEOM,
                         load_out_of_stock_points as _load_out_of_stock_points,
                         merge_out_of_stock_points as _merge_out_of_stock_points)
import legacy_used


logger = logging.getLogger(__name__)

# #5087: アフィリエイトタグの SSOT は commit 済みの hugo/config.toml の
# [params].amazonPartnerTag。以前はここと post.md.j2 が旧トラッキング ID を
# 個別にハードコードしており、同一ページ内でリンクごとに ID が食い違っていた。
#
# secret (AMAZON_PARTNER_TAG) を SSOT にしなかったのは、この関数を呼ぶ
# build_post.py が **secret の無い環境で走るレンダリング経路**だから。
# navi.omcha.jp への実配信は .gitlab-ci.yml の pages ジョブが担っており
# (README/CLAUDE.md 参照: GitHub Actions は main へ push するだけで配信しない)、
# 同ファイルの冒頭コメントに明記されている通りこのビルドに secret は渡していない。
# secret を SSOT にすると配信ビルドで未設定 → 誤った既定へ落ちる/警告がログに
# 埋もれて誰も気付かない、という #4793 と同型の退行を生む。
# secret はあくまで任意のオーバーライドとして残す (設定されていれば優先)。
#
# commit 済み SSOT からも読めない場合は例外で落とす。設定ファイルの破損か
# 読み込みバグ以外に起こり得ないので、空文字や旧 ID へ黙って落ちる経路は残さない。
_HUGO_CONFIG_DEFAULT = pathlib.Path("hugo/config.toml")


def _load_committed_amazon_partner_tag(hugo_config_path: pathlib.Path = _HUGO_CONFIG_DEFAULT) -> str:
    if not hugo_config_path.exists():
        raise RuntimeError(
            f"amazonPartnerTag SSOT missing (#5087): {hugo_config_path} not found"
        )
    try:
        with hugo_config_path.open("rb") as f:
            config = tomllib.load(f)
    except tomllib.TOMLDecodeError as e:
        raise RuntimeError(
            f"amazonPartnerTag SSOT unreadable (#5087): failed to parse {hugo_config_path}: {e}"
        ) from e
    params = config.get("params")
    tag = params.get("amazonPartnerTag") if isinstance(params, dict) else None
    if not tag or not isinstance(tag, str):
        raise RuntimeError(
            f"amazonPartnerTag SSOT missing (#5087): [params].amazonPartnerTag "
            f"not set in {hugo_config_path}"
        )
    return tag


def _resolve_amazon_partner_tag(hugo_config_path: pathlib.Path = _HUGO_CONFIG_DEFAULT) -> str:
    tag = get_secret("AMAZON_PARTNER_TAG")
    if tag:
        return tag
    return _load_committed_amazon_partner_tag(hugo_config_path)


# omcha-ops#19 P1: レンダリング済み Markdown の Amazon リンクに tag= を強制する。
#
# post.md.j2 の affiliate_url マクロは sources 一覧にしか掛かっておらず、
# price-card (product.prices.amazon.url) / competitor カード (c.url) /
# 販売終了時の search_url は **データに入っていた URL をそのまま出力**していた。
# fetch_amazon.py が secret 不在時にタグ無し URL を書き込んだ分と、Jules が
# 本文に直接書いた素の Amazon リンクが、そのまま配信に載っていた
# (2026-08-28 実測: 配信 HTML 18,021 本中 92 本がタグ無し)。
#
# 加えて **navi 以外のトラッキング ID が混じっていた**。#5087 より前のデータに
# 由来する 別サイトのトラッキング ID が 89 本残っており、navi の
# ページから出たクリックが別サイトの ID に計上されていた。タグ無しと同じく
# ここで SSOT の値に揃える。
#
# 個別の出力箇所を潰して回るのは漏れが再発するので、テンプレの外・レンダリング
# 直後の 1 点で強制する。ここを通らない Amazon リンクは生成物に存在しない。
_AMAZON_LINK_RE = re.compile(r'https?://(?:www\.)?amazon\.co\.jp/[^\s"\'<>)\]]*')
_EXISTING_TAG_RE = re.compile(r"(?P<lead>[?&]tag=)(?P<tag>[^&]*)")
# 文末・箇条書き中の URL に食い込む句読点は URL の一部ではない。剥がしてから
# 判定する (剥がした分は置換結果の後ろに戻す)。
_URL_TRAILING_PUNCT = ".,;:!、。）】」"


def _force_amazon_partner_tag(text: str, tag: str) -> str:
    """text 中の amazon.co.jp リンクすべてを ``tag=<tag>`` に揃えて返す。

    - タグ無しなら付ける。別 ID が入っていれば SSOT の値へ書き換える。
    - fragment (``#customerReviews``) は query の後ろに残す。
    - 既存 query があれば ``&`` で継ぐ。``?`` で終わっている壊れた URL
      (Jules が本文に書いた ``.../dp/ASIN?`` 形) はそのまま ``?tag=`` になる。
    """
    if not tag:
        raise RuntimeError(
            "amazonPartnerTag is empty; refusing to render Amazon links without a tag"
        )

    def _repl(m: "re.Match[str]") -> str:
        url = m.group(0)
        trailing = ""
        while url and url[-1] in _URL_TRAILING_PUNCT:
            trailing = url[-1] + trailing
            url = url[:-1]
        if not url:
            return m.group(0)
        base, sep, frag = url.partition("#")
        existing = _EXISTING_TAG_RE.search(base)
        if existing is not None:
            if existing.group("tag") == tag:
                return m.group(0)
            base = _EXISTING_TAG_RE.sub(lambda t: t.group("lead") + tag, base, count=1)
            return f"{base}{sep}{frag}{trailing}"
        if "?" in base:
            joiner = "" if base.endswith(("?", "&")) else "&"
        else:
            joiner = "?"
        return f"{base}{joiner}tag={tag}{sep}{frag}{trailing}"

    return _AMAZON_LINK_RE.sub(_repl, text)


# 2026-10-29: navi.omcha.jp がバリューコマースの登録サイトとして承認された。
# それまで navi の Yahoo! リンクはおもちゃいろ (omcha.jp) のサイト ID を借りていて、
# 記事データ (data/articles/*.json の prices.yahoo.url など) と data/raw に
# 旧 ID が約 7,600 本焼き込まれている。データを一括で書き換えると走行中の
# add-article-* PR と衝突するので、_force_amazon_partner_tag と同じく
# レンダリング直後の 1 点で SSOT (config.toml) の値に揃える。
#
# pid はプログラムごとの ID なので、sid/pid を無条件に上書きすると Yahoo 以外の
# プログラムのリンクが壊れる。置き換えるのは旧 Yahoo の組と一致するものだけ。
_VC_LEGACY_YAHOO_IDS = frozenset({("3746014", "891670125")})
_VC_LINK_RE = re.compile(
    r'https?://ck\.jp\.ap\.valuecommerce\.com/servlet/referral\?[^\s"\'<>)\]]*'
)
_VC_PARAM_RE = re.compile(r"(?P<lead>(?:\?|&|&amp;))(?P<key>sid|pid)=(?P<val>\d+)")


def _force_vc_site_ids(text: str, sid: str, pid: str) -> str:
    """text 中の旧 ID の VC リンクを ``sid=<sid>&pid=<pid>`` に揃えて返す。

    sid/pid が空 (config.toml が読めない) なら何もしない。リンクを消すより
    旧 ID のまま出す方がよい (_load_committed_affiliate_param と同じ縮退)。
    """
    if not sid or not pid:
        return text

    def _repl(m: "re.Match[str]") -> str:
        url = m.group(0)
        found = {p.group("key"): p.group("val") for p in _VC_PARAM_RE.finditer(url)}
        if (found.get("sid"), found.get("pid")) not in _VC_LEGACY_YAHOO_IDS:
            return url
        new = {"sid": sid, "pid": pid}
        return _VC_PARAM_RE.sub(
            lambda p: f"{p.group('lead')}{p.group('key')}={new[p.group('key')]}", url
        )

    return _VC_LINK_RE.sub(_repl, text)


# #2817 Phase 2: JP タグ/ブランド名を Hugo タクソノミー URL (tags/brands) に
# 書き込む直前で英語スラッグへ変換する。data/articles/*.json (原本) は JP のまま
# 触らない — 変換はこの Hugo content 生成の一点だけで起きる。
_TERM_SLUGS = TermSlugMap()


def _term_to_slug(term: str) -> str:
    """data/term_slugs.yaml から引く。未登録の新規用語は get_or_create() で
    その場生成する (brand alias 優先 → ASCII透過 → pykakasi ローマ字化の同じ
    品質ロジック)。ただし build_post.py はこの新規割当を data/term_slugs.yaml
    へ永続化しない (in-memory のみ) — 永続化は 04-validate-article-pr.yml の
    ensure_tag_slugs.py (#2817 Phase 4) が PR 内で責任を持つ。build 時の
    get_or_create() はそれが未実行の場合でも壊れた slug を出さない安全網。
    """
    return _TERM_SLUGS.get_or_create(term)


SUFFIX_SKIP = (".enrichment", ".seo", ".quality")

# Issue #2711: a rewrite produces a new ``YYYY-MM-DD-<ASIN>.json`` body alongside
# the old one ("replace, don't pre-delete"); the stale body is removed only after
# the replacement lands (rewrite_queue.cleanup_completed). During that window two
# bodies share the same ``/products/<ASIN>/`` URL, so render only the newest-dated
# body per ASIN to avoid a duplicate-URL collision. A not-yet-regenerated ASIN
# keeps rendering its old body (no 404). Sorting by stem puts the newest date last.
_PRIMARY_RE = re.compile(r"-(B0[A-Z0-9]{8})$")


def _winning_stems(src_path: pathlib.Path) -> set[str]:
    """Return the set of file stems that are the newest body per ASIN.

    Files whose stem does not match ``*-<ASIN>`` (no parseable ASIN) always win
    (kept as-is) so unrelated/legacy filenames are never dropped.
    """
    newest: dict[str, str] = {}
    passthrough: set[str] = set()
    for f in src_path.glob("*.json"):
        if f.stem.endswith(SUFFIX_SKIP):
            continue
        m = _PRIMARY_RE.search(f.stem)
        if not m:
            passthrough.add(f.stem)
            continue
        asin = m.group(1)
        # Stem is ``YYYY-MM-DD-<ASIN>``; lexical max == newest date.
        if asin not in newest or f.stem > newest[asin]:
            newest[asin] = f.stem
    return set(newest.values()) | passthrough


BADGE_FIELDS = ("availability", "loyalty_points", "savings_percentage", "free_shipping")


SEO_KEYS = (
    "title_variants",
    "meta_description_optimized",
    "h1_recommendation",
    "h2_recommendations",
    "faq_extended",
    "breadcrumbs",
    "jsonld",
    "internal_link_suggestions",
)


def _load_optional_json(path: pathlib.Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        print(f"  ! skip malformed {path.name}: {e}")
        return {}


def _merge(data: dict[str, Any], extra: dict[str, Any], keys: tuple[str, ...]) -> None:
    for key in keys:
        if key in extra and key not in data:
            data[key] = extra[key]


def _load_raw_amazon_index(raw_path: pathlib.Path) -> dict[str, dict[str, Any]]:
    """Return {asin: item} from data/raw/amazon.json, or {} if absent/malformed.

    Used to back-fill availability / loyalty_points / savings_percentage into
    article JSON when the upstream generator (Jules) did not include them.
    """
    if not raw_path.exists():
        return {}
    try:
        raw = json.loads(raw_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}
    return {it.get("asin"): it for it in raw.get("items", []) if it.get("asin")}


def _load_per_asin_competitors(per_asin_root: pathlib.Path, asin: str) -> list[dict[str, Any]]:
    """Return the API-fetched competitor list for ``asin`` (possibly empty).

    Written by fetch_amazon.py as
    ``data/raw/per_asin/<ASIN>/competitors.json`` with shape
    ``{asin, fetched_at, competitors: [{asin, name, image, price, url, features}]}``.
    Every entry has a verified ASIN, image, and affiliate URL — so they can
    replace Jules-hallucinated ``competitive_analysis[]`` items wholesale.
    """
    p = per_asin_root / asin / "competitors.json"
    if not p.exists():
        return []
    try:
        payload = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return []
    items = payload.get("competitors") if isinstance(payload, dict) else None
    return [c for c in items if isinstance(c, dict) and c.get("asin")] if isinstance(items, list) else []


def _price_comparison_label(target_price: int, competitor_price: int) -> str:
    """競合の絶対価格と本品との差額を一体表示する。
    差額のみ出すと「2,087円高い」だけが残り、本品/競合の基準価格が見えず
    読者が判断できない問題があったため、必ず競合の絶対価格を先に出す。
    """
    if not competitor_price:
        return ""
    abs_yen = f"¥{competitor_price:,}"
    if not target_price:
        return abs_yen
    diff = competitor_price - target_price
    if abs(diff) < 100:
        return f"{abs_yen}（本品とほぼ同価格）"
    diff_yen = f"{abs(diff):,}円"
    rel = f"本品より{diff_yen}安い" if diff < 0 else f"本品より{diff_yen}高い"
    return f"{abs_yen}（{rel}）"


_COMPETITOR_NAME_MAX = 38
_COMPETITOR_FEATURE_MAX = 60
_COMPETITOR_TOP_N = 3


def _parse_age_min_months(raw: Any) -> int:
    """年齢文字列から最小月齢（months）を数値でパースする。読めなければ 0。

    0 は「0ヶ月〜」と「不明」の両方を指す。区別が要るところ (front matter の
    age_min_months) は _parse_age_min_months_or_none を使う (#9186)。
    """
    months = _parse_age_min_months_or_none(raw)
    return 0 if months is None else months


def _parse_age_min_months_or_none(raw: Any) -> int | None:
    """年齢文字列から最小月齢（months）をパースする。読めなければ None (不明)。

    「対象年齢の記載なし」「全年齢」などは不明として None を返し、
    「0ヶ月〜」「0歳〜」のように 0 と書かれたものだけを 0 にする (#9186)。
    数字が無くても「小学生以上」「大人向け」は age_semantics の規則で読む。
    """
    if not raw:
        return None
    raw_str = str(raw).strip()
    if not raw_str:
        return None

    # 特集リスト・年齢別 hub と同じ読み方にする (build_feature_lists.parse_min_months。記事ページだけ
    # 別の正規表現で読んでいたため、「7ヵ月〜」が 7 歳、「0.5歳〜」が 5 歳、
    # 「1歳7ヶ月〜」が 7ヶ月、「6ヶ月〜1歳半」が 18ヶ月 と読まれていた)。
    months = parse_min_months(raw_str)
    if months is not None:
        return months

    # 単位の無い数値 (例: "3+") と「20代〜」。特集リスト側には無い、記事ページだけの従来の読み方。
    # 「130cm目安」「体重100kg以下」のような年齢でない数は読まない
    m_num = re.match(r"(?:\D*年齢)?\D{0,8}?(\d{1,2})(?!\d)\s*(?:代|\+|＋|以上|[〜～~\-－]|[(（]|$)"
                     r"(?!\s*\d+\s*(?:cm|mm|kg|g|ml|m|センチ|キロ|分|時間|個|本|枚|ピース|人))", raw_str, re.I)
    if m_num:
        return int(m_num.group(1)) * 12

    return None


def _raw_age_text(data: dict[str, Any]) -> Any:
    """記事 JSON から対象年齢の文字列を拾う (front matter の age_min_months と同じ順番)。

    順番は age_semantics.article_age_text にだけ書く (知育スコアも同じ文字列で採点する)。
    """
    return article_age_text(data)


def _persona_age_text(data: dict[str, Any]) -> str | None:
    """冒頭「この記事はこんな方へ」に出す対象年齢の文字列 (確認済みの年齢が無いとき)。

    書き手の persona_fit.age_range をそのまま出していたため、商品カード・比較表
    (front matter の age_min_months = product.target_age 優先) と食い違う記事があった。
    例: 冒頭「3歳〜6歳」、カードは「6歳〜」(2026-12-06 の実測で 30 本)。
    下限が食い違うときは、age_min_months と同じ文字列 (_raw_age_text) を出す。
    節句・正月の飾り物は年齢を出さない (「0歳〜」は遊ぶ年齢ではない。#9186)。
    """
    persona = data.get("persona_fit") if isinstance(data.get("persona_fit"), dict) else {}
    text = persona.get("age_range")
    if not text:
        return None
    if is_seasonal_decoration(*seasonal_names(data)):
        return None
    resolved = _resolve_age_min_months(data)
    shown = _parse_age_min_months_or_none(text)
    if resolved is not None and shown is not None and shown != resolved:
        raw = _raw_age_text(data)
        if raw and _parse_age_min_months_or_none(raw) == resolved:
            return str(raw)
    return str(text)


def _is_real_brand(raw_brand: Any) -> bool:
    """構造化データ (JSON-LD) の brand に出してよい名前か。

    「ノーブランド」「不明」はブランドの名前ではないので出さない (32 本に出ていた。
    2026-12-06)。表記ゆれの正規化 (レゴ(LEGO) → レゴ) はしない: 「フィッシャープライス」
    → 「マテル」のようにブランドをメーカー名へ寄せる正規化は、brand としては元の方が正しい。
    """
    if not raw_brand or not str(raw_brand).strip():
        return False
    return brand_display_name(raw_brand, normalize_brand(raw_brand)) != "ノーブランド"


def _resolve_age_min_months(data: dict[str, Any]) -> int | None:
    """記事の対象年齢の下限 (月齢)。不明なら None。

    front matter の ``age_min_months`` (Hugo の年齢フィルタ・関連の帯) と、関連の
    おすすめを選ぶ索引 (_build_article_index) の両方がこれを使う。読み方を 1 か所に
    して、Python で選んだカードと Hugo で見える年齢がずれないようにする
    (navi-brain#165 T2)。

    - 節句・正月の飾り物は None (「0歳〜」は初節句の赤ちゃんを指し、遊ぶ年齢ではない。#9186)
    - data/age_overrides.json の確認済みの年齢 (出典付き) は、記事の表記より優先する
    """
    age = _parse_age_min_months_or_none(_raw_age_text(data))
    if is_seasonal_decoration(*seasonal_names(data)):
        age = None
    override = override_age_months(data)
    if override is not None:
        age = override
    return age


# Issue #1301 B4 Stage 2: Article 単位 JSON-LD の reviewedBy / creator 用定数。
# Person @id / URL は hugo/config.toml の authorProfile.founders と
# hugo/content/author/<slug>.md の Person @id (#person fragment) と同期必須。
# 変更時は 3 箇所同時更新。
_SITE_BASE_URL = "https://navi.omcha.jp"

PERSON_IROPAPA: dict[str, Any] = {
    "@type": "Person",
    "@id": f"{_SITE_BASE_URL}/author/iropapa/#person",
    "name": "いろパパ",
    "url": f"{_SITE_BASE_URL}/author/iropapa/",
}
PERSON_IROMAMA: dict[str, Any] = {
    "@type": "Person",
    "@id": f"{_SITE_BASE_URL}/author/iromama/#person",
    "name": "いろママ",
    "url": f"{_SITE_BASE_URL}/author/iromama/",
}

# 安全性 reviewer (いろママ) 判定のシグナル。
_MAMA_NAME_TOKENS: tuple[str, ...] = (
    "ままごと", "おままごと", "ぬいぐるみ", "歯固め", "おしゃぶり", "離乳",
)
_MAMA_TAG_TOKENS: frozenset[str] = frozenset({
    "食育", "ベビー", "0歳", "1歳", "2歳", "ぬいぐるみ", "安全", "離乳",
})

# 分析 reviewer (いろパパ) 判定のシグナル。
_PAPA_NAME_TOKENS: tuple[str, ...] = (
    "プログラミング", "ロボット", "stem", "知育ロボ", "ドローン", "コーディング",
)
_PAPA_TAG_TOKENS: frozenset[str] = frozenset({
    "stem", "プログラミング", "ロボット", "コスパ", "電子工作", "実験",
})

# 3 歳未満は安全性 reviewer (誤飲リスク年齢圏)。
_AGE_MAMA_THRESHOLD_MONTHS: int = 36


def _determine_reviewers(
    product: dict[str, Any], tags: list[str] | None
) -> list[dict[str, Any]]:
    """商品特性に応じて記事の reviewer (Person) を判定する。

    Issue #1301 B4 Stage 2: AI 下書き + 人間レビューを JSON-LD で分離するための
    担当 founder ルーティング。

    判定優先順位:
        1. いろママ — 安全性が主軸: 36 ヶ月未満 / 安全性タグ / 食育系名
        2. いろパパ — 分析が主軸: STEM / プログラミング / コスパ タグ・名
        3. どちらでもない — 両者連名 (default = dual review で E-E-A-T 強)

    Returns:
        Person dict のリスト (要素数 1 or 2)。
    """
    try:
        age_min = int(product.get("age_min_months") or 0)
    except (TypeError, ValueError):
        age_min = 0

    name_lower = str(product.get("name") or "").lower()
    tags_lower = {str(t).lower() for t in (tags or []) if t}
    mama_tag_lower = {t.lower() for t in _MAMA_TAG_TOKENS}
    papa_tag_lower = {t.lower() for t in _PAPA_TAG_TOKENS}

    # いろママ判定 (誤飲リスク年齢 + 食育・安全タグ + 食/縫いぐるみ系名)
    if (
        (age_min and age_min < _AGE_MAMA_THRESHOLD_MONTHS)
        or (tags_lower & mama_tag_lower)
        or any(tok.lower() in name_lower for tok in _MAMA_NAME_TOKENS)
    ):
        return [PERSON_IROMAMA]

    # いろパパ判定 (STEM・分析タグ + 機械系名)
    if (
        (tags_lower & papa_tag_lower)
        or any(tok.lower() in name_lower for tok in _PAPA_NAME_TOKENS)
    ):
        return [PERSON_IROPAPA]

    # default: 両者連名 (dual review)
    return [PERSON_IROPAPA, PERSON_IROMAMA]


# AI 下書き責任の Organization (creator) 定数。
ORG_OMOCHAIRO_EDITORIAL: dict[str, Any] = {
    "@type": "Organization",
    "name": "おもちゃいろ編集部",
    "url": f"{_SITE_BASE_URL}/about/",
}
ORG_AI_AGENT: dict[str, Any] = {
    "@type": "Organization",
    "name": "おもちゃロボ (AI 編集システム)",
    "description": "Amazon・楽天・Yahoo! ショッピングの市場データを集約し、記事下書きとスコア計算を担当する AI エージェント。",
}


def _build_webpage_jsonld(
    *,
    product: dict[str, Any],
    tags: list[str] | None,
    title: str,
    date: str,
    lastmod: str,
    asin: str,
) -> dict[str, Any]:
    """商品ページの WebPage JSON-LD を構築する。

    Issue #1301 B4 Stage 2:
        - author     = Organization (公開責任 = おもちゃいろ編集部)
        - reviewedBy = Person (担当 founder、_determine_reviewers で判定)
        - creator    = Organization (AI 編集システム / 下書き責任)

    既存の Product / FAQ / Breadcrumb JSON-LD と並列で emit される (既存非破壊)。
    """
    reviewers = _determine_reviewers(product, tags)
    page_url = f"{_SITE_BASE_URL}/products/{asin.lower()}/"
    reviewed_by: Any = reviewers[0] if len(reviewers) == 1 else reviewers
    return {
        "@context": "https://schema.org",
        "@type": "WebPage",
        "@id": f"{page_url}#webpage",
        "url": page_url,
        "name": title,
        "author": ORG_OMOCHAIRO_EDITORIAL,
        "reviewedBy": reviewed_by,
        "creator": ORG_AI_AGENT,
        "datePublished": date,
        "dateModified": lastmod,
        "isPartOf": {
            "@type": "WebSite",
            "url": f"{_SITE_BASE_URL}/",
        },
    }


# AI 編集システム (おもちゃロボ) を Review の author として利用する Person 定義。
# Person 表現の理由: schema.org の Review.author は Person/Organization。
# Google の Review snippet 適格条件で「author は識別可能な実体」が求められる。
# Organization (ORG_AI_AGENT) ではなく Person 扱いで sameAs と organization 親で
# 「AI 編集システムである」事実を示しつつ、Review snippet として認識される形にする。
PERSON_OMOCHAIRO_BOT: dict[str, Any] = {
    "@type": "Person",
    "@id": f"{_SITE_BASE_URL}/about/#omochairo-bot",
    "name": "おもちゃロボ",
    "url": f"{_SITE_BASE_URL}/about/",
    "description": (
        "Amazon・楽天・Yahoo! ショッピングの市場データを集約し、"
        "記事下書きとスコア計算を担当する AI 編集システム。"
        "本サイトの全レビューは おもちゃロボ の独自スコア (作り手の確かさ / 学べる / 遊びの幅 / 長く遊べる) に基づく。"
    ),
}


def _page_score(data: dict[str, Any], score_result: ScoreResult | None = None) -> ScoreResult | None:
    """そのページに出す知育スコア。点を付けない品・ブランドの無い記事は None。

    冒頭の点・一覧・検索エンジン向けの評価 (_rating_jsonld) はすべてこの値から作る。
    """
    product = data.get("product") if isinstance(data.get("product"), dict) else {}
    if not product.get("brand") or no_score_items.is_no_score(product.get("asin")):
        return None
    # #1107: main loop が enrichment 後に算出済みならそれを使い、二重に計算しない
    return score_result if score_result is not None else calculate_score(
        data, normalize_brand(product["brand"]), asin=product.get("asin"))


def _rating_jsonld(ivs_score: float) -> dict[str, str]:
    """検索エンジン向けの評価の値 (navi-brain#292)。ページの点 (総合点 ÷ 20) を丸めずに出す。

    以前は記事 JSON の product.ivs_score (書き手の古い値) を読み、無ければ 4.0 にしていたので、
    8 割の品でページの点と違う値を検索エンジンに伝えていた。既定値は置かない
    (点が無いなら評価を出さない)。
    """
    return {"ratingValue": str(ivs_score), "bestRating": "5", "worstRating": "1"}


def _set_aggregate_rating(data: dict[str, Any], score: ScoreResult | None) -> dict[str, Any]:
    """Product の JSON-LD に評価を入れ (点が無ければ外し)、その Product を返す。

    reviewCount は 1 に固定する (おもちゃロボの評価 1 件。レビューの件数を装わない)。
    """
    product_ld = (data.get("jsonld") or {}).get("product")
    if not isinstance(product_ld, dict):
        return {}
    product_ld.pop("aggregateRating", None)
    if score is not None:
        product_ld["aggregateRating"] = {
            "@type": "AggregateRating",
            **_rating_jsonld(score.ivs_score),
            "reviewCount": "1",
            "description": "おもちゃロボによる知育スコア評価",
        }
    return product_ld


def _build_review_jsonld(
    *,
    product: dict[str, Any],
    title: str,
    date: str,
    ivs_score: float,
    review_body: str,
    asin: str,
    aggregate_rating: dict[str, Any] | None = None,
    offers: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Issue #1301 B5: Product.aggregateRating とは別に独立した Review JSON-LD を構築。

    aggregateRating は「サイトの集約評価」を示すが、Google の Review snippet 適格には
    「個別レビュー (Review エンティティ)」も必要。本関数は おもちゃロボ による
    独自レビュー 1 件を Review として emit する。

    - author: PERSON_OMOCHAIRO_BOT (AI 編集システム)
    - itemReviewed: Product (name/image を最小限再掲)
    - reviewRating: ページの点と同じ値 (_rating_jsonld)
    - reviewBody: editorial_comment / verdict / closing から抽出
    - datePublished: 記事公開日

    review_body が空 (= 抽出失敗) の場合は None を返し、emit しない。
    """
    name = product.get("name") or title
    image = product.get("image") or ""
    if not name or not review_body:
        return None
    page_url = f"{_SITE_BASE_URL}/products/{asin.lower()}/"
    item_reviewed: dict[str, Any] = {
        "@type": "Product",
        "name": name,
    }
    if image:
        item_reviewed["image"] = image
    raw_brand = product.get("brand")
    if _is_real_brand(raw_brand):
        item_reviewed["brand"] = {"@type": "Brand", "name": raw_brand}
    # GSC 商品スニペット要件: itemReviewed の Product 自体も
    # offers / review / aggregateRating のいずれかを持たないと
    # 「裸の Product」として無効判定される。メイン Product と同じ
    # aggregateRating / offers を再掲し、独立した有効エンティティにする。
    if isinstance(aggregate_rating, dict) and aggregate_rating:
        item_reviewed["aggregateRating"] = aggregate_rating
    if isinstance(offers, dict) and offers:
        item_reviewed["offers"] = offers
    return {
        "@context": "https://schema.org",
        "@type": "Review",
        "@id": f"{page_url}#review",
        "itemReviewed": item_reviewed,
        "author": PERSON_OMOCHAIRO_BOT,
        "reviewRating": {"@type": "Rating", **_rating_jsonld(ivs_score)},
        "reviewBody": review_body,
        "datePublished": date,
        "publisher": ORG_OMOCHAIRO_EDITORIAL,
    }


def _build_howto_jsonld(
    *,
    product: dict[str, Any],
    data: dict[str, Any],
    asin: str,
) -> dict[str, Any] | None:
    """Issue #1301 B6: 「{product} を選ぶ前の確認ステップ」HowTo schema を構築。

    既存の narrative 構造 (lead / why_this_product / gift_appeal / daily_use /
    safety_note / closing) から 4-5 ステップを programmatic に組み立てる。

    HowTo schema は「複数ステップの手順」を要求するため、ナレーション本文を
    そのまま流すのではなく、確認すべき観点を 4 ステップに固定化する:

        Step 1: 対象年齢を確認 — age_min_months から月齢 / 歳を文字列化
        Step 2: 何が伸びるかを確認 — narrative.why_this_product から抜粋
        Step 3: 日常での使い方 — narrative.daily_use から抜粋
        Step 4: 安全認証を確認 — narrative.safety_note から抜粋

    各ステップ本文が空なら HowTo を emit しない (None 返し)。
    """
    name = product.get("name") or data.get("title") or ""
    if not name:
        return None
    nar = data.get("narrative") or {}
    if not isinstance(nar, dict):
        return None

    def _trim(text: Any, limit: int = 200) -> str:
        if not isinstance(text, str):
            return ""
        s = re.sub(r"\s+", " ", text.strip())
        if not s:
            return ""
        if len(s) <= limit:
            return s
        return s[: limit - 1].rstrip("、。・,. ") + "..."

    steps: list[dict[str, Any]] = []

    # Step 1: 対象年齢
    age_min: int = 0
    try:
        age_min = int(product.get("age_min_months") or 0)
    except (TypeError, ValueError):
        age_min = 0
    if age_min > 0:
        if age_min < 12:
            age_label = f"生後 {age_min} ヶ月以上"
        else:
            years = age_min // 12
            age_label = f"{years} 歳以上"
        steps.append({
            "@type": "HowToStep",
            "position": 1,
            "name": "対象年齢を確認",
            "text": f"{name}の対象年齢は {age_label}。お子さまの月齢/年齢が合うかを最初に確認してください。",
        })

    # Step 2: 何が伸びるか (why_this_product)
    why_text = _trim(nar.get("why_this_product"))
    if why_text:
        steps.append({
            "@type": "HowToStep",
            "position": len(steps) + 1,
            "name": "何が伸びるかを確認",
            "text": why_text,
        })

    # Step 3: 日常での使い方
    daily_text = _trim(nar.get("daily_use"))
    if daily_text:
        steps.append({
            "@type": "HowToStep",
            "position": len(steps) + 1,
            "name": "日常での使い方をイメージ",
            "text": daily_text,
        })

    # Step 4: 安全認証 / 安全性
    safety_text = _trim(nar.get("safety_note"))
    if safety_text:
        steps.append({
            "@type": "HowToStep",
            "position": len(steps) + 1,
            "name": "安全性を確認",
            "text": safety_text,
        })

    # Step 5 (optional): 贈り物としての適性
    gift_text = _trim(nar.get("gift_appeal"))
    if gift_text:
        steps.append({
            "@type": "HowToStep",
            "position": len(steps) + 1,
            "name": "贈り物としての適性を確認",
            "text": gift_text,
        })

    # 最低 2 ステップ無いと HowTo として弱い
    if len(steps) < 2:
        return None

    page_url = f"{_SITE_BASE_URL}/products/{asin.lower()}/"
    image = product.get("image") or ""
    howto: dict[str, Any] = {
        "@context": "https://schema.org",
        "@type": "HowTo",
        "@id": f"{page_url}#howto",
        "name": f"{name} を選ぶ前に確認したい {len(steps)} つのポイント",
        "description": (
            f"{name} を購入する前にチェックすべき観点を、おもちゃロボが整理しました。"
            f"対象年齢・知育効果・日常での使い方{'・安全性' if safety_text else ''}を順番に確認することで、"
            "ご家庭にぴったりかを判断できます。"
        ),
        "step": steps,
    }
    if image:
        howto["image"] = image
    return howto


def _extract_review_body(data: dict[str, Any]) -> str:
    """Issue #1301 B5: Review.reviewBody に流す本文を記事 JSON から抽出する。

    優先順位:
        1. editorial_comment (おもちゃロボの締め所感) — 簡潔・主観あり・最適
        2. narrative.closing — narrative の締め
        3. verdict — Stage 2 enrichment 後の結論
        4. narrative.lead — fallback

    280 文字以内に丸める (Google の Review snippet は短文を好む)。
    """
    candidates = [
        data.get("editorial_comment"),
    ]
    nar = data.get("narrative")
    if isinstance(nar, dict):
        candidates.append(nar.get("closing"))
        candidates.append(nar.get("lead"))
    candidates.append(data.get("verdict"))

    for c in candidates:
        # 締めの文が全部落ちた記事の固定文 (navi-brain#241) はレビュー本文にしない
        if isinstance(c, str) and c.strip() and c.strip() != _CLOSING_ALL_DROPPED_TEXT:
            s = re.sub(r"\s+", " ", c.strip())
            if len(s) <= 280:
                return s
            return s[:277].rstrip("、。・,. ") + "..."
    return ""


def _get_development_stage(age_min_months: int | None, stages_data: dict[str, Any]) -> dict[str, Any] | None:
    """最小月齢から、合致する最適な発達段階のデータを取り出す。

    対象年齢が不明 (None) なら出さない。0 に落とすと「このおもちゃの対象年齢
    (0〜2ヶ月) における発達の目安」と、事実と違う年齢を記事に書いてしまう (#9186)。
    大人向け (18 歳以上) も子どもの発達段階に当てはまらないので出さない。
    """
    if not stages_data or age_min_months is None or age_min_months >= ADULT_AGE_MONTHS:
        return None
    stage_keys = []
    for k in stages_data.keys():
        if k.endswith('m'):
            try:
                stage_keys.append(int(k[:-1]))
            except ValueError:
                pass
    stage_keys.sort()
    
    selected_key = 0
    for sk in stage_keys:
        if age_min_months >= sk:
            selected_key = sk
        else:
            break
            
    return stages_data.get(f"{selected_key}m")


# omcha-ops#19 P2: Amazon らくらくベビー (ベビーレジストリ) の導線。
#
# アソシエイトの Bounty (登録 1 件あたりの固定報酬) は、おもちゃ 1 個の
# 商品紹介料と桁が違う。にもかかわらず navi 側には導線が 1 本も無かった
# (2026-08-28 実測: baby-reg / registry / bounty の grep ヒットゼロ)。
# navi の読者 (乳児向け知育玩具を探している保護者) は登録対象そのもの。
#
# **全記事には出さない。** 対象年齢が 0 歳台 (0〜11 か月) の記事だけに出す。割引が使えるのは
# 出産の少し後までなので、1 歳からの商品を見ている人には当てはまらない。3 歳以上の記事に
# 出しても登録に至らないクリックが増えるだけになる。
#
# 割引率は data/baby_registry.yaml に確かめた日と一緒に置き、期限を過ぎたら数字なしの文に戻す。
_BABY_REGISTRY_URL_DEFAULT = "https://www.amazon.co.jp/baby-reg/"
_BABY_REGISTRY_MAX_AGE_MONTHS = 11
_BABY_REGISTRY_TERMS_DEFAULT = pathlib.Path(__file__).resolve().parents[1] / "data" / "baby_registry.yaml"

# 「0ヶ月〜」も「対象年齢の記載なし」「大人向け」も _parse_age_min_months は
# 同じ 0 を返す。月齢の値だけでは前者 (乳児向け) と後者 (不明) を区別できない
# ので、数値付きの年齢表記があることを別に確かめる。数値が無ければ対象外に
# 倒す — 判定できない記事に広告を足さない側が安全。
_AGE_HAS_NUMBER_RE = re.compile(r"\d+\s*(?:歳|才|ヶ月|ヵ月|カ月|ケ月|か月)")


def _load_baby_registry_url(hugo_config_path: pathlib.Path = _HUGO_CONFIG_DEFAULT) -> str:
    """[params].babyRegistryUrl を読む。未設定なら既定の公式 URL。

    tag= はここでは付けない。付けるのは _force_amazon_partner_tag の 1 点だけ
    (#19 P1 の「強制は 1 箇所」の設計をここでも崩さない)。
    """
    if not hugo_config_path.exists():
        return _BABY_REGISTRY_URL_DEFAULT
    try:
        with hugo_config_path.open("rb") as f:
            config = tomllib.load(f)
    except tomllib.TOMLDecodeError:
        return _BABY_REGISTRY_URL_DEFAULT
    params = config.get("params")
    url = params.get("babyRegistryUrl") if isinstance(params, dict) else None
    if isinstance(url, str) and url.strip():
        return url.strip()
    return _BABY_REGISTRY_URL_DEFAULT


def _is_baby_targeted_age(raw: Any) -> bool:
    """対象年齢の生文字列が「0 歳台 (0〜11 か月)」を指しているか。"""
    if not raw:
        return False
    raw_str = str(raw).strip()
    if not _AGE_HAS_NUMBER_RE.search(raw_str):
        return False
    return _parse_age_min_months(raw_str) <= _BABY_REGISTRY_MAX_AGE_MONTHS


def _baby_registry_offer(path: pathlib.Path = _BABY_REGISTRY_TERMS_DEFAULT,
                         today: date | None = None) -> dict[str, Any] | None:
    """らくらくベビーの割引の数字。確かめた日から期限内のときだけ返し、過ぎたら None (数字なしの文)。

    条件は Amazon の都合で変わる。古い割引率を出し続けないよう、期限はビルドのたびに見る。
    値が欠けている・読めないときも None に倒す。
    """
    try:
        raw = yaml.safe_load(pathlib.Path(path).read_text(encoding="utf-8"))
        verified = raw["verified_on"]
        if not isinstance(verified, date):
            verified = date.fromisoformat(str(verified))
        age = ((today or datetime.now(_JST_TZ).date()) - verified).days
        nums = [raw[k] for k in ("prime_percent", "member_percent", "max_spend_yen", "after_birth_days",
                                 "valid_days")]
        if any(type(n) is not int or n <= 0 for n in nums):
            return None
        prime, member, cap, after, valid = nums
        if not 0 <= age <= valid or max(prime, member) > 100 or cap < 10000:
            return None
    except (OSError, yaml.YAMLError, KeyError, TypeError, ValueError):
        return None
    return {"prime": prime, "member": member, "after_birth_days": after, "max_spend_man": cap // 10000,
            "examples": [{"spend": label, "off": f"{yen * prime // 100:,}"}
                         for label, yen in (("5,000", 5000), ("5万", 50000)) if yen <= cap]}


def _build_baby_registry_context(raw_age: Any, url: str,
                                 override_months: int | None = None) -> dict[str, Any] | None:
    """対象年齢が 0 歳台なら登録の案内のコンテキスト、そうでなければ None。

    data/age_overrides.json に人が確かめた対象年齢があれば、記事の表記よりそちらで決める
    (記事が「0歳〜」でもメーカーが 4 歳以上としている物に乳児向けの導線を出さない)。
    """
    if not url:
        return None
    if override_months is not None:
        baby = override_months <= _BABY_REGISTRY_MAX_AGE_MONTHS
    else:
        baby = _is_baby_targeted_age(raw_age)
    return {"url": url} if baby else None


_TRAILING_BRACKET_RE = re.compile(r"\s*[（(\[【][^）)\]】]*[）)\]】]\s*$")


def _shrink_competitor_name(name: str) -> str:
    """カード見出し用に商品名を縮める。Amazon タイトルは長すぎてカードが
    崩れるため一定文字数で省略。末尾の括弧コピー (例 ``【...優秀賞】``
    ``(対象年齢:1歳半以上)``) は情報量が低いので 1 ブロックずつ剥がす。
    """
    if not name:
        return ""
    s = name.strip()
    while True:
        stripped = _TRAILING_BRACKET_RE.sub("", s).strip()
        if stripped == s or not stripped:
            break
        s = stripped
    if len(s) <= _COMPETITOR_NAME_MAX:
        return s
    return s[: _COMPETITOR_NAME_MAX - 1].rstrip("、。・,. ") + "…"


def _shrink_competitor_feature(text: str) -> str:
    """カード内の feature_comparison を 1 行プレビューに丸める。"""
    if not text:
        return ""
    s = re.sub(r"\s+", " ", text.replace("**", "")).strip()     # 商品説明に入っている強調の記号は落とす
    # 「特徴：」プレフィックスは付けたまま受け取るのでそのまま縮める
    if len(s) <= _COMPETITOR_FEATURE_MAX:
        return s
    return s[: _COMPETITOR_FEATURE_MAX - 1].rstrip("、。・,. ") + "…"


def _current_amazon_price(
    asin: str,
    frozen_price: int,
    watch_index: dict[str, "price_overlay.PriceObservation"] | None,
    per_asin_root: pathlib.Path | None,
) -> int:
    """記事ページ自身と同じ規則で「今の Amazon 価格」を返す (navi-brain#165)。

    main loop の ``_apply_price_overlay`` (日次 → 週次の観測で上書き) →
    ``_apply_amazon_discontinued`` (snapshot が gone なら 0) →
    ``_apply_amazon_unpriced`` (観測なし・snapshot が価格を返さないなら 0) と同じ結果になる。
    観測源を渡されなければ (``watch_index`` も ``per_asin_root`` も無い) 凍結価格のまま。
    """
    if per_asin_root is not None and _amazon_snapshot_status(per_asin_root, asin) == "gone":
        return 0
    obs = None
    if watch_index:
        obs = watch_index.get(asin.strip().upper())
    if obs is None and per_asin_root is not None:
        obs = price_overlay.resolve(asin, per_asin_root=per_asin_root)
    if obs is not None and isinstance(obs.price, int) and obs.price > 0:
        return obs.price
    if obs is not None and obs.used_price is not None:
        return 0  # 新品の出品が無く中古だけ。凍結した新品の価格に戻さない
    if frozen_price > 0 and per_asin_root is not None:
        item = _load_per_asin_amazon(per_asin_root, asin)
        if item is not None:
            try:
                observed = int(item.get("price") or 0)
            except (TypeError, ValueError):
                observed = 0
            if observed <= 0:
                return 0
    return frozen_price


def _build_article_index(
    src_path: pathlib.Path,
    per_asin_root: pathlib.Path | None = None,
    watch_index: dict[str, "price_overlay.PriceObservation"] | None = None,
    prepare_prices: Callable[[dict[str, Any]], Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """Return {asin: {slug, ivs_score_100, ivs_score, name, image, amazon_price}}.

    Used so competitor cards can deep-link to an existing internal article
    (with the article's IVS score badge) and so we can auto-recommend
    score-similar internal articles as additional competitor cards (#508).

    Scores are recomputed via :func:`score_calculator.calculate` for every
    article rather than read from ``product.ivs_detail.total_100``. The JSON
    field is written by Jules at article creation and only refreshed in-memory
    via the per-article ``data["score"]`` render context (built from a fresh
    ``ScoreResult`` in the main loop, post enrichment + price backfill), so
    cross-article references (similar / same-price-band cards) would otherwise
    surface stale Jules-era values that disagree with the score on the target
    article's own page (#1089).

    ``prepare_prices`` は main loop が記事ページの点数を出す前に当てる価格の補完
    (:func:`_apply_price_inputs`) を同じ引数で当てる関数。渡されたときは記事の
    写しに当ててから点数を計算する。点数の「楽天・Yahoo の取扱」「価格」の要素は
    補完後の ``product.prices`` を読むので、当てないと 🆚 / 💴 のカードの点数が
    相手の記事ページの点数とずれる (#2688 の見直しで全記事の約 3 分の 1)。
    """
    index: dict[str, dict[str, Any]] = {}
    if not src_path.exists():
        return index
    winners = _winning_stems(src_path)  # #2711: newest body per ASIN only
    for f in src_path.glob("*.json"):
        if f.stem.endswith(SUFFIX_SKIP):
            continue
        if f.stem not in winners:
            continue
        try:
            meta = json.loads(f.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        slug = meta.get("slug") or f.stem
        product = meta.get("product") if isinstance(meta.get("product"), dict) else {}
        asin = product.get("asin")
        if not asin:
            m = re.search(r"-(B0[A-Z0-9]{8})$", f.stem)
            if m:
                asin = m.group(1)
        if not asin or asin in index:
            continue
        amazon_price_obj = (product.get("prices") or {}).get("amazon") or {}
        try:
            amazon_price = int(amazon_price_obj.get("price") or 0) if isinstance(amazon_price_obj, dict) else 0
        except (TypeError, ValueError):
            amazon_price = 0
        # navi-brain#165: 自記事の価格は main loop で日次観測に上書きされる
        # (_apply_price_overlay → _apply_amazon_discontinued → _apply_amazon_unpriced)。
        # 候補側も同じ順で揃えないと、💴 同じ価格帯の帯判定・🆚 の「◯円安い」が
        # 自記事 = 今の価格 / 候補 = 執筆時点の価格 で比べることになる。
        amazon_price = _current_amazon_price(asin, amazon_price, watch_index, per_asin_root)

        ivs_score_100: int | None = None
        ivs_score: float | None = None
        score_parts: tuple[str, dict[str, int]] | None = None  # (種類, 点の内訳)。「ふつう」の計算に使う
        raw_brand = product.get("brand")
        nb = normalize_brand(raw_brand) if raw_brand else None
        # navi-brain#291: 紙の絵本には点を付けない (古い記事の ivs_detail にも戻さない)
        book_guide = picture_book_guide.view(asin, product.get("target_age"))
        no_score = no_score_items.is_no_score(asin)
        if nb is not None and not no_score:
            try:
                score_src = meta
                if prepare_prices is not None:
                    score_src = copy.deepcopy(meta)
                    score_product = score_src.setdefault("product", {})
                    if not score_product.get("asin"):
                        score_product["asin"] = asin
                    # 記事ページは FAQ サイドカー (.seo.json) の faq_extended を足し、公式の
                    # 手順が無い「遊び方」の FAQ を落としてから点数を出す。カードの点数も
                    # 同じ入力で出す (main loop の SEO_KEYS の _merge と filter_howto_faq と同じ)。
                    _merge(score_src, _load_optional_json(src_path / f"{slug}.seo.json"), SEO_KEYS)
                    if per_asin_root is not None:
                        howto = official_howto.load(asin, per_asin_root)
                        for faq_key in ("faq", "faq_extended"):
                            score_src[faq_key], _ = official_howto.filter_howto_faq(
                                score_src.get(faq_key), howto)
                    prepare_prices(score_src)
                sr = calculate_score(score_src, nb, asin=asin)
                ivs_score_100 = int(sr.total_100)
                ivs_score = float(sr.ivs_score)
                score_parts = (sr.labels.get("kind") or "toy", sr.breakdown)
            except Exception:
                # Fall through to JSON-cached value below if recompute fails.
                ivs_score_100 = None
                ivs_score = None
        if ivs_score_100 is None and not no_score:
            ivs_detail = product.get("ivs_detail") if isinstance(product.get("ivs_detail"), dict) else {}
            cached_100 = ivs_detail.get("total_100")
            if isinstance(cached_100, (int, float)) and cached_100 > 0:
                ivs_score_100 = int(cached_100)
            cached_score = product.get("ivs_score")
            if isinstance(cached_score, (int, float)) and cached_score > 0:
                ivs_score = float(cached_score)

        # amazon.json は画像と種類 (カテゴリ名) の両方に使うので 1 回だけ読む
        amazon_item = load_amazon_item(per_asin_root, asin)
        tags = [t for t in (meta.get("tags") or []) if isinstance(t, str) and t]
        brand = nb.canonical if nb is not None and not nb.exclude_from_taxonomy else None
        index[asin] = {
            "slug": slug,
            "ivs_score_100": ivs_score_100,
            "ivs_score": ivs_score,
            "score_parts": score_parts,
            "book_guide": book_guide,
            "no_score": no_score,
            "name": product.get("name") or "",
            # #2812: 関連商品・比較カードも記事ページと同じ amazon.json の画像に揃える
            # (記事ページ自身は _enforce_amazon_image で上書き済みだが、この索引は生 JSON)。
            "image": amazon_image(amazon_item)
            or (product.get("image") if isinstance(product.get("image"), str) else ""),
            "amazon_price": amazon_price,
            # navi-brain#165 T2: 関連のおすすめの共通条件 (年齢・種類・ブランド) に使う
            "age_min_months": _resolve_age_min_months(meta),
            "toy_types": toy_type.classify_article(meta, amazon_item),
            "theme_text": " ".join([str(meta.get("title") or ""), str(product.get("name") or ""),
                                     str(product.get("name_full") or ""), *tags,
                                     *[str(x) for x in (meta.get("keywords") or [])],
                                     *[str(x) for x in (product.get("features") or [])],
                                     *[str(x) for x in (product.get("edu_domains") or [])]]).lower(),
            "brand": brand,
            "series": _series_tags(brand, tags),
        }
    return index


def _apply_price_inputs(
    data: dict[str, Any],
    *,
    raw_amazon_index: Any,
    price_watch_index: Any,
    per_asin_root: pathlib.Path,
    rakuten_matched_index: Any,
    yahoo_matched_index: Any,
    shop_stale_cutoff: Any,
    amazon_partner_tag: str,
) -> tuple[Any, bool, bool]:
    """記事の ``product.prices`` を今の価格にそろえる補完をまとめて当てる。

    main loop (記事ページ) と :func:`_build_article_index` (🆚 / 💴 のカードの点数) の
    両方がこの 1 つの関数を通す。点数の「楽天・Yahoo の取扱」「価格」の要素は補完後の
    価格を読むので、片方だけに手順を足すとカードとページの点数がずれる。

    戻り値: (``_apply_price_overlay`` の出どころ, Amazon 取り扱い終了か,
    凍結価格を落としたか)。集計は呼び出し側が行う。
    """
    _backfill_amazon_badges(data, raw_amazon_index, per_asin_root)
    # #4007: 凍結した Amazon 価格を日次観測で上書き (_attach_market_prices の
    # _recompute_best_price より前に置くことで最安バッジまで整合する)。
    overlay_src = _apply_price_overlay(data, price_watch_index, per_asin_root)
    _attach_price_freshness(data, per_asin_root)
    _attach_market_prices(data, rakuten_matched_index, yahoo_matched_index, shop_stale_cutoff)
    amazon_discontinued = _apply_amazon_discontinued(data, per_asin_root, amazon_partner_tag)
    # 記事 JSON の Amazon URL が空のまま価格だけ入る商品のリンクを補う (navi-brain#211)。
    # 取り扱い終了 (url をわざと空にする) の判定より後に呼ぶ。
    _backfill_amazon_url(data, per_asin_root, amazon_partner_tag)
    # 最新 snapshot が価格を返さない出品の凍結価格を落とす (2026-08-09)。
    # _attach_market_prices の後・_apply_amazon_discontinued と同じ位置。
    unpriced_cleared = bool(_apply_amazon_unpriced(data, per_asin_root))
    return overlay_src, bool(amazon_discontinued), unpriced_cleared


def _build_asin_to_slug_map(src_path: pathlib.Path) -> dict[str, str]:
    """Back-compat thin wrapper around :func:`_build_article_index`."""
    return {asin: meta["slug"] for asin, meta in _build_article_index(src_path).items()}


def _site_base_path(config_path: pathlib.Path) -> str:
    """Extract the path component of ``baseURL`` from hugo/config.toml.

    Returns e.g. ``/amazon`` for ``https://omochairo.github.io/amazon/``,
    or ``""`` when the site is served at the host root. Hugo does not
    rewrite raw <a href> URLs emitted from our jinja template, so the
    GitHub-Pages subpath has to be baked in here.
    """
    if not config_path.exists():
        return ""
    try:
        for line in config_path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped.lower().startswith("baseurl"):
                continue
            m = re.search(r"['\"]([^'\"]+)['\"]", stripped)
            if not m:
                return ""
            from urllib.parse import urlparse
            return urlparse(m.group(1)).path.rstrip("/")
    except OSError:
        return ""
    return ""


def _attach_internal_links(
    data: dict[str, Any],
    article_index: dict[str, dict[str, Any]],
    site_base_path: str,
) -> None:
    """Mark each competitor entry with ``internal_url`` and the existing
    article's IVS score badge when we already publish an article for that
    ASIN (#508). The current article's own ASIN is excluded so a card never
    self-links.

    Accepts either the rich ``_build_article_index`` mapping or the legacy
    ``_build_asin_to_slug_map`` ``{asin: slug}`` mapping for back-compat;
    in the latter case only ``internal_url`` is attached.
    """
    ca = data.get("competitive_analysis")
    if not isinstance(ca, list) or not article_index:
        return
    product = data.get("product") if isinstance(data.get("product"), dict) else None
    self_asin = product.get("asin") if product else None
    for c in ca:
        if not isinstance(c, dict):
            continue
        asin = c.get("asin")
        if not asin or asin == self_asin:
            continue
        entry = article_index.get(asin)
        if entry is None:
            continue
        if isinstance(entry, str):
            # legacy {asin: slug} shape
            c["internal_url"] = f"{site_base_path}/products/{asin.lower()}/"
            continue
        # URL structure moved from /posts/{slug}/ to /products/{asin}/
        # (See #511). Hugo aliases handle 301 redirects for the old paths.
        c["internal_url"] = f"{site_base_path}/products/{asin.lower()}/"
        score_100 = entry.get("ivs_score_100")
        if isinstance(score_100, (int, float)) and score_100 > 0:
            c["internal_ivs_score_100"] = int(score_100)
        score = entry.get("ivs_score")
        if isinstance(score, (int, float)) and score > 0:
            c["internal_ivs_score"] = float(score)


# Issue #3332 N3 消費側: SEO sidecar (`<slug>.seo.json`) が提案する
# internal_link_suggestions を本文 (narrative) へ決定的に注入する。
_INTERNAL_LINK_SECTIONS: frozenset[str] = frozenset({
    "how_to_choose", "why_this_product", "daily_use", "gift_appeal",
})
_INTERNAL_LINK_DENYLIST: frozenset[str] = frozenset({
    "この商品", "こちら", "詳しくは", "関連記事",
})
_INTERNAL_LINK_DYNAMIC_WORDS: tuple[str, ...] = (
    "価格", "最安", "在庫", "セール", "%オフ", "割引",
)
# 「円」「ポイント」は素の語で弾くと「楕円形のピース」(図形パズル/形合わせ商品の
# 形状説明) や「着目ポイント」(= 要点) まで落ちるので、金額 (数字/漢数詞 + 円) と
# ポイント還元の文脈でのみ弾く。generate_faq_seo.py の禁止規則と同じ意図
# (動的事実 = 時間で変化する事実だけを禁止する)。
_INTERNAL_LINK_PRICE_RE = re.compile(r"[\d０-９一二三四五六七八九十百千万数][\d,，]*\s*円")
_INTERNAL_LINK_POINT_RE = re.compile(
    r"ポイント(還元|付与|進呈|アップ|バック|倍)|ポイントが?(貯ま|付く|つく)|ポイ活"
)
_INTERNAL_LINK_ANCHOR_MIN = 4
_INTERNAL_LINK_ANCHOR_MAX = 30
_INTERNAL_LINK_MAX_PER_ARTICLE = 3
# anchor に含まれると `[anchor](url)` の markdown リンク構文自体を破壊する文字
# (#3332 レビュー指摘: 例 anchor「テスト[注釈]付き」→ 壊れたリンクを生成する)。
_INTERNAL_LINK_ANCHOR_FORBIDDEN_CHARS: tuple[str, ...] = (
    "[", "]", "(", ")", "\n", "\r", "`",
)
# 文末句読点で終わる anchor は一文まるごとのリンク化に見え不自然 (供給側
# generate_internal_links.py と同じ規則を消費側でも独立実装。#3332 検証規則13)
_INTERNAL_LINK_SENTENCE_FINAL_PUNCTUATION: tuple[str, ...] = ("。", "！", "？", ".", "!", "?")

_INTERNAL_LINK_MD_RE = re.compile(r"\[[^\]\n]*\]\([^)\n]*\)")
_INTERNAL_LINK_TAG_RE = re.compile(r"<[^>\n]+>")


def _internal_link_overlaps_markup(text: str, start: int, end: int) -> bool:
    """anchor の出現区間 ``[start, end)`` が既存の markdown リンクまたは HTML
    タグの区間と重なっているかを判定する (#3332 検証規則6: 入れ子防止)。"""
    for pattern in (_INTERNAL_LINK_MD_RE, _INTERNAL_LINK_TAG_RE):
        for m in pattern.finditer(text):
            if start < m.end() and end > m.start():
                return True
    return False


def _inject_internal_links(
    data: dict[str, Any],
    article_index: dict[str, dict[str, Any]],
    site_base_path: str,
) -> tuple[int, int]:
    """SEO sidecar (``<slug>.seo.json``) 由来の ``internal_link_suggestions`` を
    narrative 本文へ決定的な文字列置換で注入する (#3332 N3 消費側)。

    LLM 由来の提案は一切信用せず、逐語一致・許可セクション・実在確認などの
    検証規則に一つでも落ちた提案は無条件 drop する (fail-closed)。1 件の drop
    が他の提案の処理を妨げないよう提案ごとに独立して判定し、例外は投げない。

    検証規則 (全て drop 判定):
        1. anchor_text が対象段落の完全な部分文字列であること (逐語一致)
        2. section が how_to_choose/why_this_product/daily_use/gift_appeal のみ
        3. paragraph_index は対象セクションの範囲内 (str セクションは 0 のみ)
        4. target_asin が article_index (公開記事 index) に実在すること
        5. target_asin が自記事 ASIN でないこと (自己リンク禁止)
        6. anchor の出現位置が既存の markdown リンク/HTML タグと重ならないこと
        7. anchor 長が 4〜30 字であること
        8. anchor が汎用語 denylist と完全一致しないこと
        9. anchor に動的事実 (価格・在庫等) の禁止語を含まないこと
        10. 1 記事 3 本まで / 1 段落 1 本 / 1 セクション 1 本 / 同一 target 重複禁止
            (超過分は list 順で後のものを drop)
        11. anchor が文末句読点 (。！？.!?) で終わらないこと (一文まるごとの
            リンク化を防ぐ)

    戻り値: ``(injected, dropped)`` の件数タプル (build manifest 集計用)。
    """
    suggestions = data.get("internal_link_suggestions")
    if not isinstance(suggestions, list) or not suggestions:
        return (0, 0)

    narrative = data.get("narrative")
    if not isinstance(narrative, dict):
        return (0, len(suggestions))

    product = data.get("product") if isinstance(data.get("product"), dict) else {}
    self_asin = str(product.get("asin") or "").strip().upper()

    injected = 0
    dropped = 0
    used_sections: set[str] = set()
    used_paragraphs: set[tuple[str, int]] = set()
    used_targets: set[str] = set()

    for sugg in suggestions:
        if injected >= _INTERNAL_LINK_MAX_PER_ARTICLE:
            dropped += 1
            continue
        if not isinstance(sugg, dict):
            dropped += 1
            continue

        section = sugg.get("section")
        anchor = sugg.get("anchor_text")
        target_asin_raw = sugg.get("target_asin")
        paragraph_index_raw = sugg.get("paragraph_index")

        # 規則2・10 (1 セクション 1 本): allowlist 外 or 既に使用済みのセクションは drop
        if section not in _INTERNAL_LINK_SECTIONS or section in used_sections:
            dropped += 1
            continue
        if not isinstance(paragraph_index_raw, int):
            dropped += 1
            continue
        paragraph_index = paragraph_index_raw

        # 規則3: paragraph_index の範囲チェック (str セクションは 0 のみ有効)
        section_value = narrative.get(section)
        if isinstance(section_value, str):
            if paragraph_index != 0:
                dropped += 1
                continue
            paragraph_text = section_value
        elif isinstance(section_value, list):
            if paragraph_index < 0 or paragraph_index >= len(section_value):
                dropped += 1
                continue
            paragraph_text = section_value[paragraph_index]
            if not isinstance(paragraph_text, str):
                dropped += 1
                continue
        else:
            dropped += 1
            continue

        # 規則10 (1 段落 1 本)
        para_key = (section, paragraph_index)
        if para_key in used_paragraphs:
            dropped += 1
            continue

        # 規則7・8・9: anchor 自体の健全性チェック
        if not isinstance(anchor, str) or not anchor:
            dropped += 1
            continue
        if not (_INTERNAL_LINK_ANCHOR_MIN <= len(anchor) <= _INTERNAL_LINK_ANCHOR_MAX):
            dropped += 1
            continue
        # markdown リンク構文を破壊する文字 ([ ] ( ) 改行 バッククォート) を含む
        # anchor は壊れたリンクを生成するため drop (#3332 レビュー指摘)。
        if any(ch in anchor for ch in _INTERNAL_LINK_ANCHOR_FORBIDDEN_CHARS):
            dropped += 1
            continue
        # 規則11: 一文まるごとのリンク化防止
        if anchor.endswith(_INTERNAL_LINK_SENTENCE_FINAL_PUNCTUATION):
            dropped += 1
            continue
        if anchor in _INTERNAL_LINK_DENYLIST:
            dropped += 1
            continue
        if (any(w in anchor for w in _INTERNAL_LINK_DYNAMIC_WORDS)
                or _INTERNAL_LINK_PRICE_RE.search(anchor)
                or _INTERNAL_LINK_POINT_RE.search(anchor)):
            dropped += 1
            continue

        # 規則1: 逐語一致 (最初の1出現のみ対象)
        pos = paragraph_text.find(anchor)
        if pos < 0:
            dropped += 1
            continue
        # 規則6: 入れ子防止
        if _internal_link_overlaps_markup(paragraph_text, pos, pos + len(anchor)):
            dropped += 1
            continue

        # 規則4・5・10: リンク先の実在・自己リンク・同一 target 重複禁止
        if not isinstance(target_asin_raw, str) or not target_asin_raw.strip():
            dropped += 1
            continue
        target_asin = target_asin_raw.strip().upper()
        if not target_asin or target_asin == self_asin:
            dropped += 1
            continue
        if target_asin in used_targets:
            dropped += 1
            continue
        if target_asin not in article_index:
            dropped += 1
            continue

        link_md = f"[{anchor}]({site_base_path}/products/{target_asin.lower()}/)"
        new_text = paragraph_text[:pos] + link_md + paragraph_text[pos + len(anchor):]
        if isinstance(section_value, str):
            narrative[section] = new_text
        else:
            section_value[paragraph_index] = new_text

        used_sections.add(section)
        used_paragraphs.add(para_key)
        used_targets.add(target_asin)
        injected += 1

    return (injected, dropped)


# --- navi-brain#165 T2: 関連のおすすめの共通条件 ---------------------------------
# 🆚 似た商品 / 💴 同じ価格帯 / 🌱 半年〜1年後 は、ここで決めた条件を満たす記事だけを
# 候補にする (📚 関連は Hugo の related_carousel.html が同じ条件を持つ。変えるときは両方)。
#
# - 年齢: 双方の対象年齢の下限が分かっていて、差が 12 か月以内 (自記事が 6 歳以上なら
#   24 か月以内)。大人向け (18 歳以上) は大人向け同士だけ。不明の記事は出さない
# - 種類 (scripts/toy_type.py): 1 段目 = 共通の種類がある候補。足りなければ 2 段目 =
#   どちらかの種類が不明の候補まで広げる。種類が分かっていて違う候補はどの段でも出さない
# - 2 件に満たない帯は出さない (🆚 は Amazon の競合カードが別にあるので例外)
_REL_AGE_TOLERANCE = 12
_REL_AGE_TOLERANCE_OLDER = 24
_REL_AGE_OLDER_FROM = 72
_REL_MIN_CARDS = 2


def _series_tags(brand: str | None, tags: list[str]) -> list[str]:
    """記事のタグのうち、ブランドの傘下シリーズ名 (例: タカラトミーの「トミカ」) を返す。

    data/brand_taxonomy.yaml の aliases に入っているシリーズ名だけを拾う
    (「TAKARA TOMY」のような同じ名前の別表記 = name_variants は除く)。
    """
    if not brand:
        return []
    # name_variants は比較用に畳んだ (_fold) 表記の集合なので、タグも畳んでから比べる
    variants = brand_name_variants(brand) | {_fold_brand_name(brand)}
    out: list[str] = []
    for t in tags:
        if _fold_brand_name(t) in variants or t in out:
            continue
        nb = normalize_brand(t)
        if nb.match_type == "exact" and nb.canonical == brand:
            out.append(t)
    return out


def _rel_age_compatible(self_age: int | None, cand_age: int | None) -> bool:
    if self_age is None or cand_age is None:
        return False
    if (self_age >= ADULT_AGE_MONTHS) != (cand_age >= ADULT_AGE_MONTHS):
        return False
    tol = _REL_AGE_TOLERANCE_OLDER if self_age >= _REL_AGE_OLDER_FROM else _REL_AGE_TOLERANCE
    return abs(self_age - cand_age) <= tol


def _rel_type_stage(self_types: Any, cand_types: Any) -> int | None:
    """1 = 共通の種類あり / 2 = どちらかが種類不明 / None = 種類が違う (出さない)。"""
    if self_types and cand_types:
        return 1 if set(self_types) & set(cand_types) else None
    return 2


def _rel_self_profile(data: dict[str, Any], article_index: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """自記事の年齢・種類・ブランド。種類は索引 (amazon.json のカテゴリ名まで見たもの) を優先する。"""
    product = data.get("product") if isinstance(data.get("product"), dict) else {}
    asin = product.get("asin") or ""
    entry = article_index.get(asin) or {}
    types = entry.get("toy_types")
    if types is None:
        types = toy_type.classify_article(data, None)
    if "brand" in entry:
        brand = entry.get("brand")
        series = entry.get("series") or []
    else:
        nb = normalize_brand(product.get("brand")) if product.get("brand") else None
        brand = nb.canonical if nb is not None and not nb.exclude_from_taxonomy else None
        series = _series_tags(brand, [t for t in (data.get("tags") or []) if isinstance(t, str)])
    return {
        "asin": asin,
        "age": _resolve_age_min_months(data),
        "types": list(types or []),
        "brand": brand,
        "series": list(series),
    }


def _rel_staged_pick(
    candidates: list[tuple[int, Any, str, dict[str, Any]]],
    limit: int,
) -> list[tuple[int, Any, str, dict[str, Any]]]:
    """(段, 並びのキー, asin, meta) を 1 段目から並びのキー順に詰め、足りなければ 2 段目で埋める。"""
    picked: list[tuple[int, Any, str, dict[str, Any]]] = []
    for stage in (1, 2):
        for c in sorted((c for c in candidates if c[0] == stage), key=lambda c: (c[1], c[2])):
            if len(picked) >= limit:
                return picked
            picked.append(c)
    return picked


_NEARBY_SCORE_WINDOW = 5
_NEARBY_SCORE_WINDOW_WIDE = 10
_NEARBY_MAX_RECOMMENDATIONS = 2


def _recommend_nearby_competitors(
    data: dict[str, Any],
    article_index: dict[str, dict[str, Any]],
    site_base_path: str,
    amazon_partner_tag: str = "",
    window: int = _NEARBY_SCORE_WINDOW,
    limit: int = _NEARBY_MAX_RECOMMENDATIONS,
    self_score: int | float | None = None,
    wide_window: int = _NEARBY_SCORE_WINDOW_WIDE,
) -> None:
    """🆚 に、知育スコアが近い既存記事のカードを最大 ``limit`` 件足す (#508)。

    自記事の点数は ``self_score`` (main が build 時に計算した ``data["score"]`` と
    同じ値。記事ページに出ている点と同じ)。古い Jules の ``ivs_detail.total_100`` は
    見ない (navi-brain#165 T2)。無ければ何も足さない。

    候補は関連のおすすめの共通条件 (年齢・種類) を満たす記事だけ。まず点数差
    ``±window`` から 1 段目 → 2 段目の順に詰め、足りなければ ``±wide_window`` まで
    広げる。それでも無ければ足さない (Amazon から取った競合カードはそのまま残る)。
    同じ段の中は点数差の小さい順、同点は ASIN 順。
    """
    if limit <= 0 or not article_index:
        return
    product = data.get("product") if isinstance(data.get("product"), dict) else None
    if not product:
        return
    if not isinstance(self_score, (int, float)) or self_score <= 0:
        return
    target_score = int(self_score)
    profile = _rel_self_profile(data, article_index)
    target_price = 0
    amazon_price = (product.get("prices") or {}).get("amazon") or {}
    if isinstance(amazon_price, dict):
        try:
            target_price = int(amazon_price.get("price") or 0)
        except (TypeError, ValueError):
            target_price = 0

    ca = data.get("competitive_analysis")
    if not isinstance(ca, list):
        ca = []
        data["competitive_analysis"] = ca
    taken_asins = {profile["asin"]}
    for c in ca:
        if isinstance(c, dict) and c.get("asin"):
            taken_asins.add(c["asin"])

    by_window: dict[int, list[tuple[int, Any, str, dict[str, Any]]]] = {window: [], wide_window: []}
    for asin, meta in article_index.items():
        if asin in taken_asins:
            continue
        score = meta.get("ivs_score_100")
        if not isinstance(score, (int, float)) or score <= 0:
            continue
        delta = abs(int(score) - target_score)
        if delta > max(window, wide_window):
            continue
        if not _rel_age_compatible(profile["age"], meta.get("age_min_months")):
            continue
        stage = _rel_type_stage(profile["types"], meta.get("toy_types"))
        if stage is None:
            continue
        by_window[window if delta <= window else wide_window].append((stage, delta, asin, meta))

    picked = _rel_staged_pick(by_window[window], limit)
    if len(picked) < limit and wide_window > window:
        picked += _rel_staged_pick(by_window[wide_window], limit - len(picked))

    for _stage, delta, asin, meta in picked:
        ca.append({
            "asin": asin,
            "name": _shrink_competitor_name(meta.get("name") or ""),
            "image": meta.get("image") or "",
            "url": f"https://www.amazon.co.jp/dp/{asin}/?tag={amazon_partner_tag}",
            "internal_url": f"{site_base_path}/products/{asin.lower()}/",
            "internal_ivs_score_100": int(meta.get("ivs_score_100") or 0),
            "internal_ivs_score": float(meta.get("ivs_score") or 0) if meta.get("ivs_score") else None,
            "price": meta.get("amazon_price") or 0,
            "price_comparison": _price_comparison_label(target_price, meta.get("amazon_price") or 0),
            "feature_comparison": [],
            "differentiators": [],
            "recommended_by_score": True,
            "score_delta": delta,
        })


_RELATED_BOOKS_MAX = 4
_RELATED_BOOKS_AGE_GAP = 12


def _recommend_related_books(
    data: dict[str, Any],
    article_index: dict[str, dict[str, Any]],
    site_base_path: str,
    amazon_partner_tag: str,
    limit: int = _RELATED_BOOKS_MAX,
) -> None:
    """紙の絵本の 🆚 に、楽しみ方の近い絵本を最大 ``limit`` 件入れる (navi-brain#291)。

    候補は記事のある絵本だけ。年齢の下限の差が ``_RELATED_BOOKS_AGE_GAP`` か月以内で、
    楽しみ方が同じ数の多い順 → 年齢の近い順。楽しみ方が違う本は、年齢が同じときだけ足す。
    """
    profile = _rel_self_profile(data, article_index)
    if profile["age"] is None:
        return
    fun = [f["key"] for f in data["book_guide"]["fun"]]
    picked = []
    for asin, meta in article_index.items():
        guide = meta.get("book_guide")
        age = meta.get("age_min_months")
        if asin == profile["asin"] or not guide or age is None:
            continue
        shared = [f for f in guide["fun"] if f["key"] in fun]
        gap = abs(age - profile["age"])
        if gap > (_RELATED_BOOKS_AGE_GAP if shared else 0):
            continue
        picked.append((-len(shared), gap, asin, meta, shared, guide))
    picked.sort(key=lambda c: c[:3])
    data["competitive_analysis"] = [{
        "asin": asin,
        "name": _shrink_competitor_name(meta.get("name") or ""),
        "image": meta.get("image") or "",
        "url": f"https://www.amazon.co.jp/dp/{asin}/?tag={amazon_partner_tag}",
        "internal_url": f"{site_base_path}/products/{asin.lower()}/",
        "related_label": (f'{shared[0]["icon"]} 同じ「{shared[0]["label"]}」の絵本' if shared
                          else "👶 同じ年齢から楽しめる絵本"),
        "feature_comparison": [f'{r["label"]}：{r["text"]}' for r in guide["rows"]
                               if r["key"] in ("play", "age")],
    } for _n, _gap, asin, meta, shared, guide in picked[:limit]]


# compare.js の MAX と同じ (本品 + 似た商品 3 件)。
_COMPARE_LINK_MAX = 4


def _attach_compare_url(data: dict[str, Any], site_base_path: str) -> None:
    """🆚 の似た商品をまとめて /compare/ で開くリンクを ``data["compare_url"]`` に入れる (#2688)。

    対象は 🆚 のカードのうちサイト内の記事がある商品 (``internal_url`` 付き) だけ。
    /compare/ は index.json にある商品しか表示できないため、記事の無い Amazon の
    競合は入れない。並びは 🆚 のカードの順、本品を先頭に最大 ``_COMPARE_LINK_MAX`` 件。
    似た商品が 1 件も無ければ (比べる相手がいなければ) 何も入れない。
    ``data["compare_count"]`` は本品を除いた件数 (文言用)。
    """
    data.pop("compare_url", None)
    data.pop("compare_count", None)
    product = data.get("product") if isinstance(data.get("product"), dict) else None
    self_asin = str(product.get("asin") or "").strip().upper() if product else ""
    if not re.fullmatch(r"[A-Z0-9]{10}", self_asin):
        return
    ca = data.get("competitive_analysis")
    if not isinstance(ca, list):
        return
    asins = [self_asin]
    for c in ca:
        if len(asins) >= _COMPARE_LINK_MAX:
            break
        if not isinstance(c, dict) or not c.get("internal_url"):
            continue
        asin = str(c.get("asin") or "").strip().upper()
        if re.fullmatch(r"[A-Z0-9]{10}", asin) and asin not in asins:
            asins.append(asin)
    if len(asins) < 2:
        return
    data["compare_url"] = f"{site_base_path}/compare/?asins={','.join(asins)}"
    data["compare_count"] = len(asins) - 1


_SAME_PRICE_BAND_LIMIT = 4


def _resolve_price_band(price: int) -> dict[str, Any] | None:
    """Return the PRICE_BANDS entry matching ``price``, or None when outside.

    The bands are defined in :mod:`build_feature_lists` so this stays in
    lockstep with the /cospa/ navigator (links anchor to those tabs).
    """
    if not isinstance(price, int) or price <= 0:
        return None
    for band in PRICE_BANDS:
        if band["price_min"] <= price <= band["price_max"]:
            return band
    return None


def _recommend_same_price_band(
    data: dict[str, Any],
    article_index: dict[str, dict[str, Any]],
    site_base_path: str,
    limit: int = _SAME_PRICE_BAND_LIMIT,
) -> None:
    """Attach ``data["same_price_band"]`` for #586 topic-cluster internal links.

    同じ /cospa/ 価格帯の公開記事から最大 ``limit`` 件。自記事と、🆚 に出したもの
    (#1018 のスコアが近い記事を含む) は除く。

    navi-brain#165 T2: 関連のおすすめの共通条件 (年齢・種類) を満たす記事だけを候補にし、
    1 段目 (共通の種類あり) を点数の高い順に詰め、足りなければ 2 段目 (種類不明) で埋める。
    出す順は選んだカード全体を点数の高い順 (本文の「知育スコアの高い順に」と合わせる)。
    2 件に満たなければ ``same_price_band`` を付けない (テンプレートは H2 ごと出さない)。

    Skips silently if the current article has no Amazon price, no price band
    match, or fewer than 2 eligible same-band peers.
    """
    if limit <= 0 or not article_index:
        return
    product = data.get("product") if isinstance(data.get("product"), dict) else None
    if not product:
        return
    amazon_price_obj = (product.get("prices") or {}).get("amazon") or {}
    try:
        target_price = int(amazon_price_obj.get("price") or 0) if isinstance(amazon_price_obj, dict) else 0
    except (TypeError, ValueError):
        target_price = 0
    band = _resolve_price_band(target_price)
    if band is None:
        return
    profile = _rel_self_profile(data, article_index)

    taken_asins = {profile["asin"]}
    ca = data.get("competitive_analysis")
    if isinstance(ca, list):
        for c in ca:
            if isinstance(c, dict) and c.get("asin"):
                taken_asins.add(c["asin"])

    candidates: list[tuple[int, Any, str, dict[str, Any]]] = []
    for asin, meta in article_index.items():
        if asin in taken_asins:
            continue
        peer_price = meta.get("amazon_price") or 0
        # 価格不明 (取り扱い終了・価格を返さない出品) は 0。最安帯は price_min=0 なので
        # 明示的に外さないと「〜¥1,000」に ¥0 のカードが混ざる。
        if peer_price <= 0 or not (band["price_min"] <= peer_price <= band["price_max"]):
            continue
        score = meta.get("ivs_score_100")
        if not isinstance(score, (int, float)) or score <= 0:
            continue
        if not _rel_age_compatible(profile["age"], meta.get("age_min_months")):
            continue
        stage = _rel_type_stage(profile["types"], meta.get("toy_types"))
        if stage is None:
            continue
        candidates.append((stage, -int(score), asin, meta))

    picked = _rel_staged_pick(candidates, limit)
    if len(picked) < min(_REL_MIN_CARDS, limit):
        return
    picked.sort(key=lambda c: (c[1], c[2]))

    cards: list[dict[str, Any]] = []
    for _stage, neg_score, asin, meta in picked:
        cards.append({
            "asin": asin,
            "name": _shrink_competitor_name(meta.get("name") or ""),
            "image": meta.get("image") or "",
            "internal_url": f"{site_base_path}/products/{asin.lower()}/",
            "internal_ivs_score_100": -neg_score,
            "price": meta.get("amazon_price") or 0,
        })

    # NOTE: key は "cards" (not "items")。dict.items は Python の builtin method
    # で、Jinja2 の getattr → __getitem__ 解決順だと
    # ``same_price_band.items`` が bound method を返してしまい
    # ``|length`` で TypeError になる (#1078 直後に検知)。
    data["same_price_band"] = {
        "band_key": band["key"],
        "band_label": band["label"],
        "band_url": f"{site_base_path}/cospa/#cospa-band-pane-{band['key']}",
        "cards": cards,
    }


_IP_ALIASES: dict[str, tuple[str, ...]] | None = None


def _ip_hub_for_init() -> None:
    global _IP_ALIASES
    if _IP_ALIASES is None:
        from candidate_priority import load_character_terms
        terms = load_character_terms()
        _IP_ALIASES = {k: (h["character"], *terms.get(h["character"], ()))
                       for k, h in ip_hubs.IP_HUBS.items()}


IP_LINKS_MAX = 2


def _ip_hubs_for(data: dict[str, Any]) -> list[str]:
    """記事の商品が載るキャラクター別ページのキー (最大 IP_LINKS_MAX 件)。

    束ねページの商品選び (ip_hubs.select_ip_records) と同じく exclude の語を守る。
    「カーズ トミカ」のように 2 つのページに載る商品は両方へ (トミカとディズニー、トミカとプラレール)。
    """
    _ip_hub_for_init()
    out = []
    for key, aliases in _IP_ALIASES.items():
        if not ip_hubs.matches_character(data, aliases):
            continue
        ex = [ip_hubs._fold(t) for t in ip_hubs.IP_HUBS[key].get("exclude") or ()]
        if any(t and t in ip_hubs.ip_text(data) for t in ex):
            continue
        out.append(key)
    return out[:IP_LINKS_MAX]


def _recommend_next_steps(data: dict[str, Any], article_index: dict[str, dict[str, Any]],
                          site_base_path: str, *, feature_root: pathlib.Path | None = None) -> None:
    """公開中の年齢/テーマ hub と診断へ記事末の導線を付ける。"""
    feature_root = feature_root or pathlib.Path("hugo/data/features")
    try:
        entries = json.loads((feature_root / "hub_index.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        entries = []
    published = {str(e.get("key")): e for e in entries if isinstance(e, dict)}
    links: list[dict[str, str]] = []

    def add_hub(key: str) -> None:
        entry = published.get(key)
        if entry and (feature_root / f"{key}.json").is_file():
            links.append({"label": f'{entry.get("label", key)}の知育玩具ランキング',
                          "url": site_base_path + str(entry.get("url", "")), "key": key})

    profile = _rel_self_profile(data, article_index)
    age = profile["age"]
    if age is not None:
        for key, bucket in build_category_hubs.AGE_HUBS.items():
            if bucket["min_months"] <= age < bucket["max_months"]:
                add_hub(key)
                break
    prod = data.get("product") if isinstance(data.get("product"), dict) else {}
    # 記事の下に出すテーマのリンクは、題・商品名・タグだけで判定する。hub の候補選び
    # (build_category_hubs) と同じく features / keywords まで見ると、「英語の説明書」の
    # ような付随の語で「英語の知育玩具」へ送ってしまう (マグフォーマー等で実測)。
    text = " ".join([str(data.get("title") or ""), str(prod.get("name") or ""),
                     str(prod.get("name_full") or ""), *map(str, data.get("tags") or [])]).lower()
    matched = [k for k, theme in build_category_hubs.THEMES.items()
               if k in published and (feature_root / f"{k}.json").is_file()
               and build_category_hubs._matches(text, theme)]
    for key in matched[:2]:
        add_hub(key)
    # navi-brain#211: キャラクターの商品なら、そのキャラクターの選び方のページへ。
    # 配信ビルドでは build_post.py が build_category_hubs.py より先に走り、hub_index.json は
    # まだ前回のものなので、hub_index ではなく IP_HUBS (ページの .md はリポジトリにある) を見る。
    for ip_key in _ip_hubs_for(data):
        hub = ip_hubs.IP_HUBS[ip_key]
        links.append({"label": f'{hub["label"]}のおもちゃの選び方', "url": site_base_path + hub["url"], "key": ip_key})
    links.append({"label": "おもちゃ診断（約1分）", "url": site_base_path + "/diagnosis/"})
    band = data.get("same_price_band")
    if isinstance(band, dict) and band.get("band_url"):
        links.append({"label": "予算別おすすめ（同じ価格帯）", "url": band["band_url"]})
    data["next_steps"] = links if len(links) >= 2 else []


def _recommend_alternatives(data: dict[str, Any], article_index: dict[str, dict[str, Any]],
                            site_base_path: str, self_score: int | None) -> None:
    """低スコア記事向けに、同じ年齢 bucket の高スコア記事を選ぶ。"""
    data["alternatives"] = []
    if self_score is None or self_score > score_claims.LOW_TOTAL_MAX:
        return
    profile = _rel_self_profile(data, article_index)
    age = profile["age"]
    if age is None:
        return
    bucket = next((b for b in build_category_hubs.AGE_HUBS.values()
                   if b["min_months"] <= age < b["max_months"]), None)
    if bucket is None:
        return
    excluded = {profile["asin"]}
    for field in ("competitive_analysis",):
        for item in data.get(field, []) if isinstance(data.get(field), list) else []:
            if isinstance(item, dict) and item.get("asin"):
                excluded.add(item["asin"])
    band = data.get("same_price_band") or {}
    excluded.update(c.get("asin") for c in band.get("cards", []) if c.get("asin"))
    prod = data.get("product") if isinstance(data.get("product"), dict) else {}
    text = " ".join([str(data.get("title") or ""), str(prod.get("name") or ""),
                     *map(str, data.get("tags") or []), *map(str, data.get("keywords") or []),
                     *map(str, prod.get("features") or []), *map(str, prod.get("edu_domains") or [])]).lower()
    themes = {k for k, theme in build_category_hubs.THEMES.items()
              if build_category_hubs._matches(text, theme)}
    types = set(profile["types"])
    candidates = []
    for asin, meta in article_index.items():
        score = meta.get("ivs_score_100")
        cand_age = meta.get("age_min_months")
        if asin in excluded or not isinstance(score, (int, float)) or score < 75 or cand_age is None:
            continue
        if not (bucket["min_months"] <= cand_age < bucket["max_months"]):
            continue
        mtext = str(meta.get("theme_text") or meta.get("name") or "").lower()
        shared = bool(types & set(meta.get("toy_types") or [])) or any(
            build_category_hubs._matches(mtext, build_category_hubs.THEMES[k]) for k in themes)
        candidates.append((not shared, -int(score), asin, meta))
    candidates.sort(key=lambda x: (x[0], x[1], x[2]))
    # 可能なら共通テーマ/種類の商品だけに絞り、3件に届かない場合は同年齢 bucket で補う。
    shared = [x for x in candidates if not x[0]]
    picked = (shared if len(shared) >= 3 else candidates)[:3]
    if len(picked) < 3:
        return
    data["alternatives"] = [{"asin": asin, "name": _shrink_competitor_name(meta.get("name") or ""),
                             "image": meta.get("image") or "",
                             "internal_url": f"{site_base_path}/products/{asin.lower()}/",
                             "internal_ivs_score_100": -neg_score,
                             "price": meta.get("amazon_price") or 0}
                            for _not_shared, neg_score, asin, meta in picked]


# 品切れのページの「在庫のある近い商品」(案 1・2026-11-29)。クリックの多いページは
# 発売直後に Amazon で品切れになる品に偏り、店名を足して在庫を探す読者が来る。
# 今は点数の低い記事にしか代わりの枠が無く (_recommend_alternatives)、品切れの
# ページでは価格帯が決まらず 💴 同じ価格帯も出ないので、在庫を探しに来た読者に
# 次の行き先が無かった。
#
# 近さは hugo/data/semantic_related.json (#2995 の埋め込みの近傍。📚 関連する比較レビュー
# と同じデータ) で決める。年齢・種類・ブランド・タグでは「同じバンダイの仮面ライダーと
# プリキュア」を分けられず、仮面ライダーの品切れのページにプリキュアやアンパンマンが
# 並んだ (2026-11-29 の全記事ビルドで確認)。近傍なら仮面ライダーには仮面ライダー、
# トミカにはトミカが並ぶ (品切れ 367 ページ中 327 ページに 1 件以上)。
_OOS_ALT_LIMIT = 4
_OOS_ALT_BUYABLE_STATES = frozenset({"in_stock", "low_stock"})


def _amazon_out_of_stock_now(data: dict[str, Any], daily_state: str | None = None) -> bool:
    """Amazon で今品切れか。取り扱い終了 (discontinued) は別の扱いなので含めない。

    在庫の文言 (stock_status と同じ分類) を先に見る。日次の観測の文言 (``daily_state``) が
    あればそれを、無ければ記事の価格カードの文言を使う (日次の観測が価格を返さないと
    price_overlay は週次の snapshot に戻り、古い「在庫あり。」が残るため)。品切れの文言なら
    価格が残っていても品切れ、在庫あり・残りわずか・発送が遅い・予約なら品切れではない。
    文言で決まらないときだけ、価格が無く価格の記録の末尾が在庫切れの区間かで決める。
    """
    product = data.get("product") if isinstance(data.get("product"), dict) else {}
    amazon = (product.get("prices") or {}).get("amazon") if isinstance(product.get("prices"), dict) else None
    if not isinstance(amazon, dict) or amazon.get("discontinued"):
        return False
    state = daily_state if daily_state and daily_state != stock_status.STATE_UNKNOWN else None
    if state is None:
        state, _remaining = stock_status.classify_availability(amazon.get("availability"))
    if state == stock_status.STATE_OUT_OF_STOCK:
        return True
    if state != stock_status.STATE_UNKNOWN:
        return False
    try:
        price = int(amazon.get("price") or 0)
    except (TypeError, ValueError):
        price = 0
    history = data.get("price_history") if isinstance(data.get("price_history"), dict) else {}
    return price <= 0 and bool(history.get("out_of_stock_now"))


def _load_watch_stock(latest_path: pathlib.Path) -> tuple[dict[str, int], dict[str, str]]:
    """price_watch/latest.json から (今 Amazon で買える ASIN と価格, ASIN ごとの在庫の状態) を返す。

    どちらも観測が古すぎないものだけ。買える = 価格が取れていて、在庫の文言が在庫あり・
    残りわずか。``_build_article_index`` の amazon_price は、日次の観測が価格を返さないと
    週次の snapshot や記事の凍結価格に戻るので、品切れ・予約の商品が混ざる。在庫の状態は
    価格が無い観測 (品切れ) も含む。
    """
    try:
        items = json.loads(pathlib.Path(latest_path).read_text(encoding="utf-8")).get("items")
    except (OSError, json.JSONDecodeError, AttributeError):
        return {}, {}
    if not isinstance(items, dict):
        return {}, {}
    now = price_overlay._now(None)
    buyable: dict[str, int] = {}
    states: dict[str, str] = {}
    for asin, entry in items.items():
        if not isinstance(asin, str) or not isinstance(entry, dict):
            continue
        if not price_overlay._fresh(entry.get("ts"), stale_days=price_overlay.DEFAULT_WATCH_STALE_DAYS, now=now):
            continue
        key = asin.strip().upper()
        state = stock_status.classify_availability(entry.get("avail"))[0]
        states[key] = state
        try:
            price = int(entry.get("p") or 0)
        except (TypeError, ValueError):
            price = 0
        if price > 0 and state in _OOS_ALT_BUYABLE_STATES:
            buyable[key] = price
    return buyable, states


def _load_semantic_neighbors(path: pathlib.Path) -> dict[str, dict[str, float]]:
    """semantic_related.json を {ASIN: {近傍の ASIN: 近さ}} にする。

    近傍は 1 商品あたり上位数件しか無いので、向きを問わず両方に入れる (A の近傍に B が
    あれば、B の近傍にも A を入れる)。ファイルが無い・壊れているときは空 (枠は出ない)。
    """
    try:
        raw = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(raw, dict):
        return {}
    out: dict[str, dict[str, float]] = {}
    for key, rows in raw.items():
        if not isinstance(key, str) or key.startswith("_") or not isinstance(rows, list):
            continue
        a = key.strip().upper()
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("asin"), str):
                continue
            try:
                score = float(row.get("score"))
            except (TypeError, ValueError):
                continue
            b = row["asin"].strip().upper()
            if not b or b == a:
                continue
            for x, y in ((a, b), (b, a)):
                if score > out.setdefault(x, {}).get(y, -1.0):
                    out[x][y] = score
    return out


def _recommend_in_stock_alternatives(
    data: dict[str, Any],
    article_index: dict[str, dict[str, Any]],
    site_base_path: str,
    buyable: dict[str, int] | None,
    neighbors: dict[str, dict[str, float]] | None,
    daily_states: dict[str, str] | None = None,
    limit: int = _OOS_ALT_LIMIT,
) -> None:
    """Amazon で品切れのページに、在庫のある近い商品を ``data["oos_alternatives"]`` で付ける。

    候補は自記事の意味の近傍 (``neighbors``) のうち、記事があり、``buyable``
    (``_load_watch_stock``: 日次の観測で今 Amazon で買える ASIN と価格) にあり、
    関連のおすすめと同じ年齢・種類の条件を満たすもの。近い順に最大 ``limit`` 件。
    🆚・🔁 代わりに選ぶなら・💴 同じ価格帯 に出したものは除く。1 件も無ければ付けない
    (テンプレートは節ごと出さない)。
    """
    data["oos_alternatives"] = []
    if limit <= 0 or not article_index or not buyable or not neighbors:
        return
    profile = _rel_self_profile(data, article_index)
    if not _amazon_out_of_stock_now(data, (daily_states or {}).get(str(profile["asin"]).upper())):
        return
    taken = {str(profile["asin"]).upper()}
    for field in ("competitive_analysis", "alternatives"):
        items = data.get(field)
        for item in items if isinstance(items, list) else []:
            if isinstance(item, dict) and item.get("asin"):
                taken.add(str(item["asin"]).upper())
    band = data.get("same_price_band") if isinstance(data.get("same_price_band"), dict) else {}
    taken.update(str(c["asin"]).upper() for c in band.get("cards") or [] if isinstance(c, dict) and c.get("asin"))

    by_upper = {a.upper(): a for a in article_index}
    candidates = []
    for cand, near in (neighbors.get(str(profile["asin"]).upper()) or {}).items():
        asin = by_upper.get(cand)
        if asin is None or cand in taken:
            continue
        meta = article_index[asin]
        price = buyable.get(cand, 0)
        if price <= 0:
            continue
        if not _rel_age_compatible(profile["age"], meta.get("age_min_months")):
            continue
        stage = _rel_type_stage(profile["types"], meta.get("toy_types"))
        if stage is None:
            continue
        candidates.append((stage, -near, asin, meta, price))
    # 種類が共通のもの (stage 1) を先に、種類不明 (stage 2) は足りないときだけ。関連のおすすめの
    # ほかの枠 (_rel_staged_pick) と同じ順。近さだけで並べると、種類不明の別物が種類の合う
    # 商品を押しのけた (2026-11-29 の事後確認: 品切れで枠の出る 324 ページ中 23 ページ)
    candidates.sort(key=lambda c: (c[0], c[1], c[2]))
    cards = []
    for _stage, _near, asin, meta, price in candidates[:limit]:
        score = meta.get("ivs_score_100")
        cards.append({"asin": asin, "name": _shrink_competitor_name(meta.get("name") or ""),
                      "image": meta.get("image") or "",
                      "internal_url": f"{site_base_path}/products/{asin.lower()}/",
                      "internal_ivs_score_100": int(score) if isinstance(score, (int, float)) and score > 0 else None,
                      "price": price})
    data["oos_alternatives"] = cards


_NEXT_PRODUCT_CARDS = 2
# カードの一言で「同じ◯◯」と言うときの、種類の短い呼び名 (data/toy_types.yaml の key)。
# outdoor は外遊び・お風呂・運動が混ざっていて一言で言えないので入れない。
_NEXT_TYPE_WORDS = {
    "puzzle": "パズル", "blocks": "ブロック・積み木", "vehicles": "乗り物", "games": "ゲーム",
    "pretend": "ごっこ遊び", "figures": "人形・フィギュア", "craft": "工作・お絵かき", "music": "楽器",
    "baby": "赤ちゃん向け", "picture_book": "絵本", "stem": "科学・プログラミング",
    "learning": "学習おもちゃ", "action": "対戦おもちゃ",
}


def _age_from_label(months: Any) -> str:
    if not isinstance(months, (int, float)):
        return ""
    m = int(months)
    if m >= 216:
        return ""
    return f"{m}か月〜" if m < 12 else f"{m // 12}歳〜"


def _next_card_why(profile: dict[str, Any], meta: dict[str, Any], price: int, self_price: int,
                   self_score: int | None, sold_out: bool = False) -> str:
    """そのカードを見る理由を、分かっている事実だけで 1 行にする。

    安い → 差額 / 同じくらい → 「ほぼ同じ値段」 / 高い → 点の差 (高いだけでは見る理由にならない)。
    ``self_price`` はこのページでいま買えるいちばん安い値段 (0 = 分からない)。``sold_out`` は、この
    商品を買える店が無いとき。そのページでは、いま買えることが見る理由になる。
    """
    common = [_NEXT_TYPE_WORDS[k] for k in profile["types"]
              if k in (meta.get("toy_types") or []) and k in _NEXT_TYPE_WORDS]
    if sold_out:
        return "いま在庫あり"
    tail = ""
    if price > 0 and self_price > 0:
        diff = self_price - price
        if abs(diff) < max(100, self_price * 0.05):
            tail = "ほぼ同じ値段"
        elif diff > 0:
            tail = f"{diff:,}円安い"
    score = meta.get("ivs_score_100")
    if not tail and self_score and isinstance(score, (int, float)) and score - self_score >= 4:
        tail = f"スコアが{int(score - self_score)}点高い"
    return tail or (f"同じ{common[0]}" if common else "近い商品")


def _build_next_cards(data: dict[str, Any], article_index: dict[str, dict[str, Any]], site_base_path: str,
                      buyable: dict[str, int] | None, neighbors: dict[str, dict[str, float]] | None,
                      self_score: int | None = None, limit: int = _NEXT_PRODUCT_CARDS) -> None:
    """価格の欄のすぐ後の「ほかの候補も見てみる」に出す商品カード (``data["next_products"]``)。

    品切れのページは在庫のある近い商品、点の低いページは代わりの候補を先に使い、足りない分を
    意味の近傍 (今買えるもの・同じ年齢と種類の条件) で埋める。値段は価格の欄に出る答えと比べるので、
    ``data["buy_offer"]`` を決めた後に呼ぶ。
    """
    profile = _rel_self_profile(data, article_index)
    me = str(profile["asin"]).upper()
    offer = data.get("buy_offer") or {}
    self_price = int((offer.get("primary") or {}).get("price") or 0)
    amazon = ((data.get("product") or {}).get("prices") or {}).get("amazon") or {}
    sold_out = self_price <= 0 and bool(
        offer.get("unavailable") or amazon.get("discontinued") or _buy_entry_out_of_stock("amazon", amazon))
    by_upper = {a.upper(): a for a in article_index}
    order = [str(c.get("asin") or "").upper() for f in ("oos_alternatives", "alternatives") for c in data.get(f) or []]
    near = []
    for cand, sim in ((neighbors or {}).get(me) or {}).items():
        meta = article_index.get(by_upper.get(cand, ""))
        if not meta:
            continue
        stage = _rel_type_stage(profile["types"], meta.get("toy_types"))
        if stage is None:
            continue
        age, cand_age = profile["age"], meta.get("age_min_months")
        if age is None or cand_age is None:
            # 対象年齢が分からない組は後回しで使う。3 歳未満のページに年齢不明の物は出さない (誤飲)。
            if (age is not None and age < 36) or (cand_age or 0) >= ADULT_AGE_MONTHS or (age or 0) >= ADULT_AGE_MONTHS:
                continue
            stage += 2
        elif not _rel_age_compatible(age, cand_age):
            continue
        near.append((stage, -sim, cand))
    order += [c for _s, _n, c in sorted(near)]
    cards: list[dict[str, Any]] = []
    for cand in dict.fromkeys(order):
        asin = by_upper.get(cand)
        price = (buyable or {}).get(cand, 0)
        if asin is None or cand == me or price <= 0:
            continue
        meta = article_index[asin]
        score = meta.get("ivs_score_100")
        cards.append({"asin": asin, "name": _shrink_competitor_name(meta.get("name") or ""),
                      "image": meta.get("image") or "", "url": f"{site_base_path}/products/{asin.lower()}/",
                      "score": int(score) if isinstance(score, (int, float)) and score > 0 else None,
                      "price": price, "age": _age_from_label(meta.get("age_min_months")),
                      "why": _next_card_why(profile, meta, price, self_price, self_score, sold_out)})
        if len(cards) >= limit:
            break
    data["next_products"] = cards
    # 案内は 1 件だけカードにする (キャラクター → テーマ → 年齢の順に、その商品に近いもの)。残りは小さなボタン。
    steps = data.get("next_steps") or []
    hubs = [s for s in steps if s.get("key")]
    rank = lambda s: 0 if s["key"].startswith("ip-") else (2 if s["key"].startswith("age-") else 1)
    data["next_hub"] = min(hubs, key=rank) if hubs else None
    data["next_chips"] = [s for s in steps if s is not data["next_hub"]]


# 🌱 半年〜1年後にこちら (epic #1365 Layer 2-⑤)。navi-brain#165 T2 で Hugo の
# future_age_carousel.html (全記事×全記事のループ) から build に移した。
_FUTURE_AGE_GAP_MIN = 4
_FUTURE_AGE_GAP_MAX = 24
_FUTURE_AGE_GAP_NEAR_MAX = 14
_FUTURE_AGE_LIMIT = 6
_FUTURE_AGE_SAME_BRAND_MAX = 3


def _recommend_future_age(
    data: dict[str, Any],
    article_index: dict[str, dict[str, Any]],
    limit: int = _FUTURE_AGE_LIMIT,
) -> None:
    """``data["future_age_cards"]`` に「半年〜1年後」のカードを入れる (front matter の future_age)。

    候補: 自記事と候補の対象年齢の下限が分かっていて、どちらも大人向け (18 歳以上) でなく、
    候補の方が 4〜24 か月上。種類は共通の種類が必須 (足りなければ種類不明まで。
    違う種類は出さない)。
    並び: ① 同じブランド (傘下シリーズのタグも同じならさらに先) → ② 年齢差 4〜14 か月 →
    ③ 知育スコアの高い順。同じブランドは ``_FUTURE_AGE_SAME_BRAND_MAX`` 件まで。
    2 件に満たなければ空 (Hugo は帯を H2 ごと出さない)。
    """
    data["future_age_cards"] = []
    if limit <= 0 or not article_index:
        return
    profile = _rel_self_profile(data, article_index)
    self_age = profile["age"]
    if self_age is None or self_age >= ADULT_AGE_MONTHS:
        return
    self_series = set(profile["series"])
    is_book = toy_type.is_trial_book(profile["asin"])  # 紙の絵本の次は紙の絵本だけ (navi-brain#291)

    candidates: list[tuple[int, Any, str, dict[str, Any]]] = []
    for asin, meta in article_index.items():
        if asin == profile["asin"] or (is_book and not meta.get("book_guide")):
            continue
        cand_age = meta.get("age_min_months")
        if cand_age is None or cand_age >= ADULT_AGE_MONTHS:
            continue
        gap = cand_age - self_age
        if not (_FUTURE_AGE_GAP_MIN <= gap <= _FUTURE_AGE_GAP_MAX):
            continue
        stage = _rel_type_stage(profile["types"], meta.get("toy_types"))
        if stage is None:
            continue
        brand_rank = 0
        if profile["brand"] and meta.get("brand") == profile["brand"]:
            brand_rank = 2 if self_series & set(meta.get("series") or []) else 1
        near = 0 if gap <= _FUTURE_AGE_GAP_NEAR_MAX else 1
        score = int(meta.get("ivs_score_100") or 0)
        candidates.append((stage, (-brand_rank, near, -score), asin, meta))

    picked: list[tuple[str, dict[str, Any]]] = []
    same_brand = 0
    for stage in (1, 2):
        for _stage, key, asin, meta in sorted(
            (c for c in candidates if c[0] == stage), key=lambda c: (c[1], c[2])
        ):
            if len(picked) >= limit:
                break
            if key[0] < 0:  # 同じブランド
                if same_brand >= _FUTURE_AGE_SAME_BRAND_MAX:
                    continue
                same_brand += 1
            picked.append((asin, meta))
    if len(picked) < _REL_MIN_CARDS:
        return
    data["future_age_cards"] = [
        {
            "path": f"/posts/{meta['slug']}",
            "asin": asin,
            "age": int(meta["age_min_months"]),
            "gap": int(meta["age_min_months"]) - self_age,
        }
        for asin, meta in picked
    ]


_CHARACTER_TERMS: dict[str, tuple[str, ...]] | None = None


def _character_terms() -> dict[str, tuple[str, ...]]:
    global _CHARACTER_TERMS
    if _CHARACTER_TERMS is None:
        from candidate_priority import load_character_terms
        _CHARACTER_TERMS = load_character_terms()
    return _CHARACTER_TERMS


def _recommend_series_siblings(
    data: dict[str, Any],
    article_index: dict[str, dict[str, Any]],
    site_base_path: str,
    self_score: int | None = None,
) -> None:
    """``data["series_siblings"]`` に同じシリーズの型違いの早見表の行を入れる (navi-brain#211 L3)。

    型違いは ``series_siblings.find_siblings`` (同じブランドで商品名がよく似た公開記事。
    違うキャラクター同士は除く)。判定は索引の商品名で行う (書き直しの待ちに積む側と同じ)。
    1 件も無ければ空 (テンプレートは表ごと出さない)。先頭の行は自記事で、名前・価格・点数は
    このページに出す値 (価格の観測・書き直しの元の名前を当てた後の data と、記事ページの点数)。
    型違いの行は索引の値 (日次の価格の観測で上書き済み)。どちらもビルド時の値なので、
    本文に価格を凍らせない。
    """
    data["series_siblings"] = []
    # navi-brain#211 R3: 型違いを比べるページがあるシリーズなら、早見表の下からそこへ送る
    product = data.get("product") if isinstance(data.get("product"), dict) else {}
    try:
        import series_compare
        data["series_compare"] = series_compare.compare_url_for(
            " ".join(str(product.get(k) or "") for k in ("name_full", "name")))
    except Exception:  # noqa: BLE001 — リンクが出ないだけ (記事のビルドは止めない)
        data["series_compare"] = None
    if not article_index:
        return
    profile = _rel_self_profile(data, article_index)
    asin = profile["asin"]
    self_entry = article_index.get(asin)
    if not asin or not self_entry:
        return
    terms = _character_terms()
    found = series_siblings.find_siblings(
        asin, self_entry.get("name") or "", profile["brand"],
        ((a, m.get("name") or "", m.get("brand")) for a, m in article_index.items()),
        character_of=lambda n: match_character({"title": n}, terms),
        brand_words=brand_name_variants(profile["brand"]),
    )
    if not found:
        return

    def row(a: str, name: str, age: Any, price: Any, score: Any, is_self: bool) -> dict[str, Any]:
        try:
            price_i = int(price or 0)
        except (TypeError, ValueError):
            price_i = 0
        return {
            "asin": a,
            "name": str(name or ""),
            "internal_url": f"{site_base_path}/products/{a.lower()}/",
            "age_label": months_label(int(age)) if isinstance(age, int) and age >= 0 else "",
            "price": max(price_i, 0),
            "score": int(score) if isinstance(score, (int, float)) and score > 0 else None,
            "is_self": is_self,
        }

    product = data.get("product") if isinstance(data.get("product"), dict) else {}
    amazon = (product.get("prices") or {}).get("amazon") if isinstance(product.get("prices"), dict) else None
    self_row = row(
        asin, product.get("name") or self_entry.get("name"), profile["age"],
        amazon.get("price") if isinstance(amazon, dict) else self_entry.get("amazon_price"),
        self_score if self_score is not None else self_entry.get("ivs_score_100"), True,
    )
    data["series_siblings"] = [self_row] + [
        row(a, article_index[a].get("name"), article_index[a].get("age_min_months"),
            article_index[a].get("amazon_price"), article_index[a].get("ivs_score_100"), False)
        for _j, a in found
    ]


def _override_competitive_analysis(
    data: dict[str, Any],
    per_asin_root: pathlib.Path,
    retired_asins: frozenset[str] = frozenset(),
) -> None:
    """If we have API-fetched competitors for this article's ASIN, replace
    ``competitive_analysis`` with entries that always resolve to a real listing
    (verified ASIN, real image URL, real affiliate URL).

    The Jules-authored ``feature_comparison`` / ``differentiators`` text is
    dropped — those routinely paired with fabricated ASINs, so trying to
    fuzzy-match them onto real competitors is worse than starting clean.
    """
    product = data.get("product") if isinstance(data.get("product"), dict) else None
    if not product:
        return
    asin = product.get("asin")
    if not asin:
        return
    if toy_type.is_trial_book(asin):
        # navi-brain#291: 紙の絵本の競合は、題の文字が似たグッズや同じ本の割高な出品が混ざる。
        # 似た商品は記事のある絵本だけから選ぶ (_recommend_related_books)
        data["competitive_analysis"] = []
        return
    # navi-brain#220: 外したページ (data/asin_redirects.json の from) は、同じ商品の
    # 別出品や付属品なので比較相手に出さない。competitors.json は取得し直すたびに
    # 戻ってくるので、データではなくここで外す。
    competitors = [
        c for c in _load_per_asin_competitors(per_asin_root, asin)
        if str(c.get("asin") or "").upper() not in retired_asins
    ]
    if not competitors:
        # Jules routinely pairs a real-sounding ``name`` with a fabricated
        # ``asin`` (sometimes one that happens to belong to a different
        # article on this very site, which would otherwise be turned into a
        # misleading internal link). Strip the ASIN entirely when we have
        # no API-verified replacement — the card still renders its text
        # block, but the thumbnail / Amazon CTA / internal-link button all
        # disappear via the ``c.asin AND (c.image OR c.internal_url)`` gate.
        ca = data.get("competitive_analysis")
        if isinstance(ca, list):
            for c in ca:
                if isinstance(c, dict):
                    c.pop("asin", None)
        return
    target_price = 0
    amazon_price = (product.get("prices") or {}).get("amazon") or {}
    if isinstance(amazon_price, dict):
        try:
            target_price = int(amazon_price.get("price") or 0)
        except (TypeError, ValueError):
            target_price = 0

    # #11926 項目3: competitors.json はタイトルの文字の近さと価格の近さだけで
    # 選ばれていて、種類を見ない (算数キューブにナーフ、ボードゲームにミニ四駆)。
    # 🆚 の後半 (_recommend_nearby_competitors) と同じ _rel_type_stage で
    # 種類が違う候補を外し、残りの上から _COMPETITOR_TOP_N 件を出す。
    # 種類が分からない候補は、もとの上位 _COMPETITOR_TOP_N 件にいたときだけ残す
    # (従来どおり)。外した枠を下位から埋めるのは、種類が同じ候補だけにする
    # (下位の種類不明で埋めると、算数キューブにソニーエンジェルが入った)。
    self_types = toy_type.classify_article(data, load_amazon_item(per_asin_root, asin))
    if self_types:
        kept = []
        for idx, c in enumerate(competitors):
            cand_item = load_amazon_item(per_asin_root, c.get("asin") or "")
            cand_types, _src = toy_type.classify(
                toy_type.browse_node_names(cand_item), [], str(c.get("name") or ""))
            stage = _rel_type_stage(self_types, cand_types)
            if stage == 1 or (stage == 2 and idx < _COMPETITOR_TOP_N):
                kept.append(c)
        competitors = kept

    new_entries: list[dict[str, Any]] = []
    for c in competitors[:_COMPETITOR_TOP_N]:
        try:
            cp = int(c.get("price") or 0)
        except (TypeError, ValueError):
            cp = 0
        raw_features = [f for f in (c.get("features") or []) if isinstance(f, str) and f.strip()]
        if raw_features:
            feature_line = _shrink_competitor_feature(f"特徴：{raw_features[0]}")
            feature_comparison = [feature_line] if feature_line else []
        else:
            feature_comparison = []
        new_entries.append({
            "asin": c["asin"],
            "name": _shrink_competitor_name(c.get("name") or ""),
            "image": c.get("image") or "",
            "url": c.get("url") or f"https://www.amazon.co.jp/dp/{c['asin']}/",
            "price": cp,
            "price_comparison": _price_comparison_label(target_price, cp),
            "feature_comparison": feature_comparison,
            "differentiators": [],
        })
    data["competitive_analysis"] = new_entries


def _load_per_asin_items(
    per_asin_root: pathlib.Path,
    asin: str,
    filename: str,
    limit: int = 5,
) -> list[dict[str, Any]]:
    """Return up to ``limit`` items from ``data/raw/per_asin/<ASIN>/<filename>``.

    Used as a fallback for the Jules-authored ``news`` / ``books`` /
    ``youtube_embeds`` fields when they come back empty. File shape:
    ``{"items": [...]}``.
    """
    p = per_asin_root / asin / filename
    if not p.exists():
        return []
    try:
        payload = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return []
    items = payload.get("items") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        return []
    return [
        it for it in items
        if isinstance(it, dict) and it.get("title") and it.get("url")
    ][:limit]


def _fallback_news_books(data: dict[str, Any], per_asin_root: pathlib.Path) -> None:
    """When the article JSON's ``news``/``books`` field is missing or empty,
    populate it from the per-ASIN snapshots written by fetch_yahoo_news.py and
    fetch_books.py. Non-empty Jules-authored values are preserved."""
    product = data.get("product") if isinstance(data.get("product"), dict) else None
    asin = product.get("asin") if product else None
    if not asin:
        return
    for key, filename in (("news", "news.json"), ("books", "books.json")):
        if data.get(key):
            continue
        items = _load_per_asin_items(per_asin_root, asin, filename)
        if items:
            data[key] = items


def _normalize_youtube_embeds(data: dict[str, Any]) -> int:
    """``data["youtube_embeds"]`` の各要素を必ず dict に揃える。返り値は捨てた数。

    テンプレは ``{{ vid.title }}`` / ``{{ vid.url }}`` で要素を読む。Jinja2 の
    ``a.b`` は「まず getattr、無ければ getitem」の順で解決するため、要素が dict
    ではなく **裸の文字列** だった場合 ``vid.title`` が ``str.title`` (束縛メソッド)
    に解決されてしまい、生成 markdown に

        - [<built-in method title of str object at 0x...>]()

    がそのまま焼き込まれる (``vid.url`` は str に属性が無く getitem も
    TypeError なので Undefined = 空文字になり ``()`` が残る)。
    2026-07-14-B097BMF5DN で実際に1件発生した。dict 以外を素通しさせない。

    裸の文字列は YouTube URL であっても救済せず落とす。関連度判定
    (filter_raw_per_asin.filter_items, strict=2) は ``title`` を見るので、
    title の無い要素は判定を一度も受けていない。B097BMF5DN の1件も、oEmbed で
    タイトルを引いて判定にかけると REJECT だった。救済すると、サイトのルール
    では載せない動画を iframe で載せることになる。
    """
    items = data.get("youtube_embeds")
    if not isinstance(items, list):
        if items:
            data["youtube_embeds"] = []
            return 1
        return 0

    cleaned: list[dict[str, Any]] = []
    dropped = 0
    for it in items:
        if isinstance(it, dict):
            # title/url が文字列以外 (dict / list / None) でもテンプレが壊れない
            # よう str へ寄せる。None は空文字にする。
            vid = dict(it)
            for key in ("title", "url", "thumbnail", "embed_html"):
                if key in vid:
                    val = vid[key]
                    vid[key] = "" if val is None else val if isinstance(val, str) else str(val)
            if vid.get("url") or vid.get("embed_html"):
                cleaned.append(vid)
            else:
                dropped += 1
            continue
        dropped += 1

    data["youtube_embeds"] = cleaned
    return dropped


def _fallback_youtube_embeds(
    data: dict[str, Any],
    per_asin_root: pathlib.Path,
    limit: int = 3,
) -> None:
    """When the article JSON's ``youtube_embeds`` field is missing or empty,
    populate it from ``data/raw/per_asin/<ASIN>/youtube.json`` (written by
    filter_raw_per_asin.py on top of fetch_youtube.py's pool). Items are
    passed through as-is; the post template reads ``vid.url`` (in
    ``youtube.com/watch?v=<id>`` format) and ``vid.title`` to build the
    iframe — no ``embed_html`` synthesis needed here. Non-empty
    Jules-authored values are preserved."""
    product = data.get("product") if isinstance(data.get("product"), dict) else None
    asin = product.get("asin") if product else None
    if not asin:
        return
    # 別の商品の動画を外す (navi-brain#309)。外して空になったら下の補完に回す
    if isinstance(data.get("youtube_embeds"), list):
        data["youtube_embeds"] = video_rejects.drop_rejected(asin, data["youtube_embeds"])
    if data.get("youtube_embeds"):
        return
    items = _load_per_asin_items(per_asin_root, asin, "youtube.json", limit=limit)
    items = video_rejects.drop_rejected(asin, exclude_title_only(items))
    if items:
        data["youtube_embeds"] = items


# UTM パラメータ: GA4 で omcha.jp 側が本サイト (amazon サブサイト) からの
# 流入を計測できるようにする。utm_content には ASIN を入れて、どの商品記事
# からの遷移かを記事単位で区別する。
_OMCHA_UTM_BASE = (
    "utm_source=omochairo-amazon"
    "&utm_medium=referral"
    "&utm_campaign=related_card"
)


def _append_omcha_utm(url: str, asin: str | None) -> str:
    """Append UTM tracking params to an omcha.jp URL. Idempotent — URLs that
    already carry ``utm_source`` are returned untouched."""
    if not url or "utm_source=" in url:
        return url
    sep = "&" if "?" in url else "?"
    suffix = _OMCHA_UTM_BASE
    if asin:
        suffix = f"{suffix}&utm_content={asin}"
    return f"{url}{sep}{suffix}"


def _attach_omcha_related(data: dict[str, Any], per_asin_root: pathlib.Path) -> None:
    """``data["omcha_related"]`` を per-ASIN キャッシュから埋める (read-only)。

    キャッシュ自体の生成は `scripts/fetch_omcha_related.py` が 01-fetch flow で
    行う (50/run × 7日 stale-first cycle、PR #486 と同型)。build_post は
    `per_asin/<ASIN>/omcha_related.json` を読んで UTM 装飾するだけ。
    Jules-authored な `omcha_related` がある場合 (今は未使用、将来の予約) はそれを優先。
    キャッシュ未存在の新規記事は no-op (次回 fetch_omcha_related サイクルでカードが出る)。

    Issue #674 でこのリファクタを実施。旧設計の問題:
    - per_asin dir に書く 24h TTL キャッシュが untracked 汚染を生んでいた
    - build_post が描画ループ内で 218 ASIN 分 omcha.jp を叩いていた
    - score_calculator._omcha_top_score() が「ファイル無→0 点」race を持っていた
    """
    if data.get("omcha_related"):
        return
    product = data.get("product") if isinstance(data.get("product"), dict) else None
    asin = product.get("asin") if product else None
    if not asin:
        return
    cache_path = per_asin_root / asin / "omcha_related.json"
    if not cache_path.exists():
        return
    try:
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return
    items = cached.get("items") if isinstance(cached, dict) else None
    if not isinstance(items, list) or not items:
        return
    # 旧キャッシュ (thumbnail フィールド無し) は古いスキーマなのでスキップ。
    # 次回 fetch_omcha_related サイクルで新スキーマに置き換わる。
    if "thumbnail" not in items[0]:
        return
    decorated: list[dict[str, Any]] = []
    for it in items[:3]:
        new_it = dict(it)
        new_it["url"] = _append_omcha_utm(new_it.get("url", ""), asin)
        decorated.append(new_it)
    data["omcha_related"] = decorated


# Marketplace / commerce listings carry no independent editorial value — they
# echo the seller's own copy. Exclude them from the third-party highlights so the
# block stays "外部の客観情報" rather than re-quoted sales copy.
_HIGHLIGHT_HOST_DENY = (
    "amazon.", "rakuten.", "yahoo.", "ebay.", "aliexpress.",
    "mercari.", "paypay", "qoo10.", "wish.com",
)
# Hosts that tend to host genuine evaluation / discussion / institutional info.
_HIGHLIGHT_HOST_PREFER = (
    "reddit.com", "note.com", "ameblo.jp", "hatena", "mamari", "comolib",
    "kakaku.com", "blog", "news", "library", ".gov", ".edu", "go.jp", "ac.jp",
)
# Parts-list / spec-dump markers — these read like a manual, not a评価.
_HIGHLIGHT_JUNK_MARKERS = ("Item number", "Qty.", "Part #", "Quantity.", "Symbol Part")
# サイトのメニュー・ログイン案内・動画ページの枠など、本文でない部分の印。
# 2026-11-24 の全記事の再現で、選ばれた引用 5,665 件のうちこれらを含むものが
# 読者に「外部ソースからわかること」として出ていた (例: YouTube の
# 「## Channel: … ### Description.」、Instagram の「Sign up for Instagram」、
# 通販サイトの「マイページログイン カートを見る」)。
_HIGHLIGHT_NAV_MARKERS = (
    "Log in", "Log In", "Sign up", "Sign Up", "Sign in", "マイページログイン",
    "会員ログイン", "ログイン・会員登録", "新規会員登録", "カートを見る",
    "カートに入れる", "コンテンツへスキップ", "Skip to content", "Channel:",
    "views ·", "公式LINE", "Expand user menu", "Open settings menu",
    "Cookie Policy", "Cookieポリシー", "Cookieを使用", "Cookieの使用", "Accept Cookies",
    "クッキーを使用", "クッキーの使用", "クッキーポリシー", "safely connected to the",
)
# 「ログイン」は「ログイン不要で遊べる」のような本文にも出るので、店のメニューの
# 語と一緒に出たときだけメニューとみなす
_HIGHLIGHT_LOGIN_NEIGHBORS = ("カート", "会員", "登録", "ログアウト", "検索", "サインアップ")
# 商品名から関係の判定に使う語を作るときに外す一般語。どの商品の引用にも
# 当たってしまい、関係の無い引用を通すため。
_HIGHLIGHT_GENERIC_TOKENS = frozenset({
    "知育玩具", "おもちゃ", "玩具", "セット", "木製", "赤ちゃん", "ベビー", "子供",
    "子ども", "こども", "キッズ", "男の子", "女の子", "プレゼント", "対象年齢",
    "誕生日", "ギフト", "出産祝い", "人気", "おすすめ", "モンテッソーリ", "知育",
    "正規品", "日本製", "シリーズ", "ブロック", "パズル", "ゲーム", "絵本", "図鑑",
    "ぬいぐるみ", "カード", "ミニカー", "フィギュア", "toy", "toys", "set", "kids",
    "baby", "the", "and", "for", "with", "large", "small", "mini", "sound",
    "color", "colors", "wood", "wooden", "キューブ", "ボール", "シール", "カラー",
    "ピース", "歳以上", "才以上", "ヶ月", "はじめての", "みんなで",
    # どの機種の引用にも当たる (navi-brain#309: 別のカメラの画素数・対象年齢が出ていた)
    "キッズカメラ", "トイカメラ", "デジタルカメラ", "カメラ",
})

# Contact-info detectors (#4150 / Refs #2995): third-party snippets sometimes
# *are* a seller's contact block (電話/FAX/Eメール) rather than editorial
# content. Cloudflare rewrites any literal email address it renders into
# /cdn-cgi/l/email-protection, which 404s on GitLab Pages (no Cloudflare
# Worker there) — so quoting one breaks the page *and* republishes a third
# party's phone/fax/email as if it were our own content. Detection keys off
# the *entity itself* (an actual email address or a hyphen-grouped Japanese
# phone/fax number) rather than label words like "FAX" or "お問い合わせ先":
# label-only matching risks false positives on unrelated prose that happens
# to mention "TEL" or "FAX" in passing, whereas the entity pattern is
# unambiguous and also catches label-less numbers. Partial-masking (redacting
# just the number) was considered and rejected — it breaks quote fidelity and
# a stripped contact block has zero reader value anyway, so dropping the
# whole snippet is simpler and safer than trying to repair it.
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
# Japanese phone/fax numbers: three hyphen-separated digit groups starting
# with 0 (03-3744-0909 / 0120-123-456 / 090-1234-5678), or the parenthesised
# area-code form ((03)3744-0909). Matching on digit *count and grouping*
# rather than digit density means genuine review figures like "対象年齢
# 3-5歳" or "全長 30cm" never match — no leading 0, no three-group hyphen
# chain.
_PHONE_RE = re.compile(
    r"(?<!\d)0\d{1,4}-\d{1,4}-\d{3,4}(?!\d)"
    r"|(?<!\d)\(0\d{1,4}\)\d{1,4}-?\d{3,4}(?!\d)"
)


def _has_japanese(text: str) -> bool:
    return any(
        "぀" <= c <= "ヿ" or "一" <= c <= "鿿"
        for c in (text or "")
    )


def _highlight_has_contact_info(text: str) -> bool:
    """True when the snippet contains an email address or a Japanese
    phone/fax number, i.e. it reads like a business's contact block rather
    than editorial content."""
    s = text or ""
    return bool(_EMAIL_RE.search(s) or _PHONE_RE.search(s))


# #10091: Tavily snippets are Markdown extracts of the source page (headings,
# list bullets, `[text](/relative/path)` links). The template HTML-escapes the
# snippet inside a raw `<details>` block, but Goldmark ends an HTML block at the
# first blank line and parses the rest as Markdown — so a snippet with "\n\n"
# leaked the third party's headings into our TOC and turned its *relative*
# links into links on navi.omcha.jp (404: /news/products_info/hoph.html).
# 2026-10-21: 154 rendered articles carried a blank-line snippet. Flatten to a
# single line of plain text so nothing in the quote is ever parsed as Markdown.
_MD_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_MD_LINK_DEST_RE = re.compile(r"\]\([^)\s]*\)")
_MD_LINE_MARKER_RE = re.compile(r"^[ \t]*(?:#{1,6}|[-+*]|>)[ \t]+", re.MULTILINE)


# 本文抽出 (r.jina.ai 等) が先頭に付ける「Title: <ページ題>」の行
_SNIPPET_TITLE_LINE_RE = re.compile(r"^Title:[^\n]*\n?", re.MULTILINE)
# 行の途中に残った見出し記号 (「…です. ## 救助チームの編成.」)
_MD_INLINE_HEADING_RE = re.compile(r"(?:(?<=\s)|^)#{1,6}(?=\s)")
# 括弧で始まる URL は、URL 本体と、空白で崩れた「key=value」の断片まで
# (「(https://…?tag=a-22 psc=1&tag=b-22)」)。括弧の無い URL は URL に使う文字だけ
# (日本語の文が直に続いても消さない)。
_SNIPPET_URL_RE = re.compile(
    r"\(https?://[A-Za-z0-9\-._~:/?#@!$&'*+,;=%]*(?:\s+[^\s)=]+=[A-Za-z0-9\-._~:/?#@!$&'*+,;=%]*)*\)?"
    r"|https?://[A-Za-z0-9\-._~:/?#@!$&'*+,;=%]+"
)


def _snippet_plain_text(snippet: str) -> str:
    """Flatten a Markdown snippet into one line of plain text: images and link
    destinations dropped, bracket markup removed, heading / list / quote
    markers stripped, whitespace (incl. blank lines) collapsed.

    navi-brain#209 の続き (2026-11-24): 本文抽出の「Title:」行・行の途中の
    見出し記号・強調の ``**``・崩れた URL (他サイトのアフィリエイトの tag 入り)
    も消す。"""
    s = _SNIPPET_TITLE_LINE_RE.sub("", snippet or "").replace("**", "")
    s = _MD_IMAGE_RE.sub(" ", s)
    s = _MD_LINK_DEST_RE.sub("]", s)
    s = s.replace("![", " ").replace("[", "").replace("]", "")
    s = _MD_LINE_MARKER_RE.sub("", s)
    s = _SNIPPET_URL_RE.sub(" ", s)
    s = _MD_INLINE_HEADING_RE.sub(" ", s)
    return " ".join(s.split())


_HIGHLIGHT_ODD_SCRIPT_RE = re.compile(
    r"[\u0100-\u024f\u0370-\u03ff\u0590-\u06ff\u0e00-\u0e7f\ua960-\ua97f\ufffd]"
)
_HIGHLIGHT_SCRIPT_RUN_RE = re.compile(r"[a-z0-9]+|[ぁ-ゖー]+|[ァ-ヺー]+|[一-龥々]+")
# 「パンどろぼう」「すみっコぐらし」のように、カタカナとひらがなが続く固有名詞
_HIGHLIGHT_KANA_RUN_RE = re.compile(r"[ァ-ヺぁ-ゖー]+")


def _highlight_name_tokens(name: str) -> list[str]:
    """商品名から、引用が「この商品の話か」を見る語を作る (NFKC・小文字・空白抜き)。
    3 文字未満と一般語は外す。"""
    norm = unicodedata.normalize("NFKC", name or "").lower()
    parts = re.split(r"[\s・/／()（）【】\[\]「」『』、,。!！?？&＆+＋~〜\-–—:：|｜]+", norm)
    # 「パンどろぼう着脱式ぬいぐるみ」と「パンどろぼう ぬいぐるみ着脱式」、
    # 「zipstring替え紐」と「ZipString の使い方」が当たるよう、文字の種類の
    # 境目 (英数・ひらがな・カタカナ・漢字) で区切った語も足す
    # ひらがなだけの語は「ちゃんと」のような普通の言葉になりやすいので使わない
    subs = [
        m.group(0) for p in parts for m in _HIGHLIGHT_SCRIPT_RUN_RE.finditer(p)
        if not re.fullmatch(r"[ぁ-ゖー]+", m.group(0))
    ] + [
        m.group(0) for p in parts for m in _HIGHLIGHT_KANA_RUN_RE.finditer(p)
        if re.search(r"[ァ-ヺ]", m.group(0)) and re.search(r"[ぁ-ゖ]", m.group(0))
    ]
    out: list[str] = []
    for p in parts + subs:
        if (len(p) >= 3 and p not in _HIGHLIGHT_GENERIC_TOKENS and not p.isdigit()
                and p not in out):
            out.append(p)
    if not any(t in subs for t in out):
        # 「将棋セット」のように、区切った後の 3 文字以上の語が無い名前は、
        # 2 文字の語 (ひらがなだけの語・一般語を除く) も足す。「将棋セット」
        # の丸ごとでは「将棋の駒の並べ方」に当たらないため
        for p in parts + subs:
            if (len(p) == 2 and p not in _HIGHLIGHT_GENERIC_TOKENS
                    and not re.fullmatch(r"[ぁ-ゖー]+", p) and p not in out):
                out.append(p)
    return out


def _highlight_is_about(src: dict[str, Any], tokens: list[str]) -> bool:
    """引用の本文かページ題に、商品名の語が 1 つでも入っているか。語が作れない
    (商品名が無い・一般語だけ) ときは判定しない。"""
    if not tokens:
        return True
    hay = unicodedata.normalize(
        "NFKC", (src.get("snippet") or "") + " " + (src.get("title") or "")
    ).lower()
    hay = "".join(hay.split())
    return any(t in hay for t in tokens)


def _highlight_snippet_ok(snippet: str) -> bool:
    """True when the snippet reads like prose a reader benefits from, not a
    digit-dense parts list, a contact block, or a stub. Used to keep the
    highlights honest."""
    s = (snippet or "").strip()
    if len(s) < 30:
        return False
    if any(m in s for m in _HIGHLIGHT_JUNK_MARKERS):
        return False
    if any(m in s for m in _HIGHLIGHT_NAV_MARKERS):
        return False
    if "ログイン" in s and any(w in s for w in _HIGHLIGHT_LOGIN_NEIGHBORS):
        return False
    # 文字コードを取り違えて読んだ文字化け (「ۡ > եȡ」「ǹ5,500」) とタイ語など、
    # 日本の読者が読めない文字が目立つもの
    odd = len(_HIGHLIGHT_ODD_SCRIPT_RE.findall(s))
    if odd >= 5 and odd / len(s) >= 0.02:
        return False
    if _highlight_has_contact_info(s):
        return False
    digits = sum(c.isdigit() for c in s)
    return digits / len(s) <= 0.25


def _highlight_score(src: dict[str, Any]) -> int:
    """Rank a third-party source for the highlights block. Higher is better.
    Japanese prose wins (reader-relevant), editorial/forum/institutional hosts
    win, and a comfortable snippet length wins."""
    host = (src.get("host") or "").lower()
    snippet = src.get("snippet") or ""
    score = 0
    if _has_japanese(snippet):
        score += 3
    if any(h in host for h in _HIGHLIGHT_HOST_PREFER):
        score += 2
    if 60 <= len(snippet) <= 300:
        score += 1
    return score


def _attach_source_highlights(
    data: dict[str, Any],
    per_asin_root: pathlib.Path,
    limit: int = 3,
) -> None:
    """Populate ``data["source_highlights"]`` from the Tavily snapshot at
    ``data/raw/per_asin/<ASIN>/third_party_sources.json``.

    This is the honest reframe of #1370: rather than passing off product-page
    copy as「購入者の声」(which the data does not actually contain — see #496:
    review fetching is no-op'd), we surface what we *do* have — attributed
    third-party snippets (forums, blogs, institutional pages) — clearly labelled
    as external information with the source host shown. Commerce listings and
    spec dumps are filtered out; one snippet per host keeps the block diverse.
    Renders only when ≥1 usable snippet survives; the template skips otherwise.
    Jules-authored ``source_highlights`` (future reservation) is preserved."""
    if data.get("source_highlights"):
        return
    product = data.get("product") if isinstance(data.get("product"), dict) else None
    asin = product.get("asin") if product else None
    if not asin:
        return
    path = per_asin_root / asin / "third_party_sources.json"
    if not path.exists():
        return
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return
    sources = payload.get("sources") if isinstance(payload, dict) else None
    if not isinstance(sources, list):
        return
    name_tokens = _highlight_name_tokens(product.get("name") or "")
    candidates = [
        {**s, "snippet": _snippet_plain_text(s.get("snippet") or "")}
        for s in sources
        if isinstance(s, dict)
    ]
    candidates = [
        s for s in candidates
        if s.get("url") and s.get("title")
        # #5490 案B: 検索語を URL に埋めただけのページは出典ではない。収集側
        # (fetch_third_party_sources._is_excluded) は塞いだが、**それ以前に集めた
        # 行が store に残っており、ここには防波堤が無かった** (2026-08-20 実測:
        # 配信物 157 ページが「出典：search.kakaku.com」等を表示)。判定は
        # score_per_asin_info が SSOT で、band 採点側は元から除外している。
        and not is_search_result_url(s.get("url") or "")
        and not any(d in (s.get("host") or "").lower() for d in _HIGHLIGHT_HOST_DENY)
        and _highlight_snippet_ok(s.get("snippet") or "")
        # 2026-11-24: 検索で拾ったページには同じシリーズの別商品・ブランドの
        # 告知・SNS の紹介文が多く、商品名の語を含まない引用の多くがそれだった
        and _highlight_is_about(s, name_tokens)
    ]
    candidates.sort(key=_highlight_score, reverse=True)
    picked: list[dict[str, Any]] = []
    seen_hosts: set[str] = set()
    for s in candidates:
        host = (s.get("host") or "").lower()
        if host in seen_hosts:
            continue
        seen_hosts.add(host)
        picked.append({
            "title": s.get("title"),
            "url": s.get("url"),
            "snippet": s["snippet"],
            "host": s.get("host") or "",
        })
        if len(picked) >= limit:
            break
    if picked:
        data["source_highlights"] = picked


def _attach_amazon_specs(
    data: dict[str, Any],
    raw_index: dict[str, dict[str, Any]],
    per_asin_root: pathlib.Path,
) -> list[str]:
    """記事の「基本スペック」表に無いピース数・遊べる人数・遊ぶ時間を、
    Amazon の商品情報 (title / features) から technical_specs.other に足す。

    記事ファイルは書き換えない (ビルドのたびに足す)。足した行を返す。
    """
    product = data.get("product") if isinstance(data.get("product"), dict) else None
    asin = product.get("asin") if product else None
    if not asin:
        return []
    item = raw_index.get(asin) or _load_per_asin_amazon(per_asin_root, asin)
    lines = amazon_specs.missing_spec_lines(data, item)
    if not lines:
        return []
    specs = data.get("technical_specs")
    if not isinstance(specs, dict):
        specs = {}
        data["technical_specs"] = specs
    other = specs.get("other")
    if isinstance(other, str):
        other = [other] if other.strip() else []
    elif not isinstance(other, list):
        other = []
    specs["other"] = list(other) + lines
    return lines


def _load_per_asin_amazon(per_asin_root: pathlib.Path, asin: str) -> dict[str, Any] | None:
    """Return the per-ASIN amazon snapshot dict, or None if absent/malformed.

    Snapshots are written by fetch_amazon.py as
    ``data/raw/per_asin/<ASIN>/amazon.json`` with shape ``{asin, fetched_at, item}``.
    Older snapshots may store the item dict at the root — both shapes are tolerated.
    """
    p = per_asin_root / asin / "amazon.json"
    if not p.exists():
        return None
    try:
        snap = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None
    if not isinstance(snap, dict):
        return None
    item = snap.get("item") if isinstance(snap.get("item"), dict) else snap
    return item if isinstance(item, dict) else None


def _attach_price_freshness(data: dict[str, Any], per_asin_root: pathlib.Path) -> None:
    """#3568 E5: 価格カードの近くに表示する「価格情報取得日」を
    ``data["price_checked_at"]`` (YYYY-MM-DD) として添付する。

    データ源は ``_apply_price_overlay`` が実際に採用した観測の時刻
    (``prices.amazon.price_observed_at``) **だけ**。取得できなければ何も設定しない
    (post.md.j2 は ``{% if price_checked_at %}`` で未設定時は非表示)。

    per_asin snapshot の ``fetched_at`` への fallback は 2026-08-09 に廃止した。
    表示日付を価格と別ソースにすると「新しい日付 + 凍結価格」という矛盾表示になる
    (#4007 のコメントが禁じていたのはまさにこれ)。しかも fallback が実際に発火するのは
    **overlay が観測を採用できなかったときだけ**で、それは「その取得で価格が得られ
    なかった」ことを意味する。つまりこの経路は構造上、常に「価格が取れなかった取得の
    日付を、記事作成時の凍結価格に貼る」動作しかしない。実データ 1900 件の replay で
    87 件が該当し、価格の古さは中央値 62 日・最大 84 日だった。
    """
    product = data.get("product") if isinstance(data.get("product"), dict) else None
    asin = product.get("asin") if product else None
    if not asin:
        return

    observed = _date_part(((product.get("prices") or {}).get("amazon") or {}).get("price_observed_at"))
    if observed:
        data["price_checked_at"] = observed


_JST_TZ = timezone(timedelta(hours=9))
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}")


def _date_part(value: Any) -> str | None:
    """観測時刻 (ISO 8601) を、日本時間の日付 YYYY-MM-DD にする。形が違えば None。

    観測の時刻は UTC で記録されている (price_watch の ts・per_asin の fetched_at・
    *_matched.json の _refreshed_at)。先頭 10 文字をそのまま取ると、日本時間の 0〜9 時の
    観測が前の日になり、同じページの在庫表 (where_to_buy_format.to_jst_date) と 1 日ずれる
    (#12283)。価格の節で日付を作るところは全部ここを通す (片方だけ変えると同じ節で 1 日ずれる)。

    - 時差付き (``+00:00`` / ``Z``) → 日本時間に直して日付を取る
    - 時差の無い日時 → UTC とみなす (このリポジトリの観測時刻はどれも UTC で書いている)
    - 日付だけ (``YYYY-MM-DD``) → そのまま
    """
    if not isinstance(value, str) or not _DATE_RE.match(value):
        return None
    try:
        if len(value) == 10:
            return date.fromisoformat(value).isoformat()   # 2026-02-30 などは None
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(_JST_TZ).strftime("%Y-%m-%d")


def _price_checked_on(key: str, entry: Any) -> str | None:
    """そのショップの価格を取った日 (YYYY-MM-DD)。分からなければ None。

    Amazon は _apply_price_overlay が採用した観測の時刻 (price_observed_at)、
    楽天・Yahoo は照合済みデータの取り直した日 (_attach_market_prices の checked_at)。
    記事の書き手が写した未確認の価格 (verified=False) には日付が無い。
    """
    if not isinstance(entry, dict):
        return None
    if key == "amazon":
        return _date_part(entry.get("price_observed_at"))
    if entry.get("verified") is False:
        return None
    return _date_part(entry.get("checked_at"))


def _last_stock(asin: str | None, stock_index: Any, per_asin_root: pathlib.Path,
                *history_roots: pathlib.Path) -> tuple[dict[str, Any] | None, bool]:
    """(Amazon の在庫の文言を最後に読めた観測 {"avail", "day", "stale"}, 今日は値段だけ取れたか)。

    「どこで買える」型かどうかに関わらず全ページで使う (残り n 点・在庫切れは、型に関係なく
    買う人の役に立つ)。
    """
    if not asin:
        return None, False
    today = stock_status.resolve_stock(asin, stock_index, per_asin_root=per_asin_root)
    price_only = today.state == stock_status.STATE_UNKNOWN and bool(today.price)
    daily, weekly = history_roots
    obs, meta = where_to_buy_format.resolve_effective_observation(
        asin, today, history_root=daily, price_history_root=weekly)
    if obs.state == stock_status.STATE_UNKNOWN:
        return None, price_only
    # 今日は値段が付いているのに、前の「在庫切れ」を今のこととして言わない (また買えるようになっている)
    stale = meta["stale"] or (price_only and obs.state == stock_status.STATE_OUT_OF_STOCK)
    return {"avail": obs.raw_avail, "day": where_to_buy_format.to_jst_date(obs.observed_at),
            "stale": stale}, price_only


_PRICE_HISTORY_MIN_POINTS = 3
_PRICE_HISTORY_MIN_SPAN_DAYS = 14
_PRICE_HISTORY_GAP_DAYS = 14  # #5120: この日数を超える観測間隔は「未観測」として破線で描く

# #5120 追補: SVG スパークラインのジオメトリ定数。マジックナンバーをテンプレ
# 側に散らさず、ここ (Python) 1箇所にまとめる。プロット領域は左に軸ラベル用の
# 余白 (52px) を確保するため x 方向だけ非対称。
_PRICE_HISTORY_SPARK_WIDTH = ARTICLE_GEOM.width
_PRICE_HISTORY_SPARK_HEIGHT = ARTICLE_GEOM.height
_PRICE_HISTORY_PLOT_X_MIN = ARTICLE_GEOM.plot_x_min
_PRICE_HISTORY_PLOT_X_MAX = ARTICLE_GEOM.plot_x_max
_PRICE_HISTORY_PLOT_Y_TOP = ARTICLE_GEOM.plot_y_top
_PRICE_HISTORY_PLOT_Y_BOTTOM = ARTICLE_GEOM.plot_y_bottom
_PRICE_HISTORY_Y_LABEL_X = ARTICLE_GEOM.y_label_x
_PRICE_HISTORY_Y_LABEL_MAX_Y = ARTICLE_GEOM.y_label_max_y
_PRICE_HISTORY_Y_LABEL_MIN_Y = ARTICLE_GEOM.y_label_min_y
_PRICE_HISTORY_X_LABEL_Y = ARTICLE_GEOM.x_label_y
_PRICE_HISTORY_LEGEND_Y = ARTICLE_GEOM.legend_y
_PRICE_HISTORY_LEGEND_DASH_LEN = ARTICLE_GEOM.legend_dash_len
_PRICE_HISTORY_LEGEND_TEXT_GAP = ARTICLE_GEOM.legend_text_gap
_PRICE_HISTORY_LEGEND_TEXT = ARTICLE_GEOM.legend_text


def _load_price_history_points(price_history_root: pathlib.Path, asin: str) -> list[dict[str, Any]]:
    """``data/price_history/<ASIN>.jsonl`` (price_history.append_price_point が
    書く append-only ログ) から有効な観測点 (source="amazon", price>0) を
    ts 昇順で返す。ファイルが無い/壊れた行は無視してベストエフォートで読む。
    """
    p = price_history_root / f"{asin.upper()}.jsonl"
    if not p.exists():
        return []
    points: list[dict[str, Any]] = []
    try:
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(rec, dict):
                continue
            if rec.get("source") != "amazon":
                continue
            price = rec.get("price")
            ts = rec.get("ts")
            if not isinstance(price, int) or isinstance(price, bool) or price <= 0:
                continue
            if not isinstance(ts, str) or not ts:
                continue
            points.append({"ts": ts, "price": price})
    except OSError:
        return []
    points.sort(key=lambda r: r["ts"])
    return points


def _merge_price_points(*lanes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """複数レーンの観測点を (ts, price) 一致で dedupe して ts 昇順で返す。

    ``build_price_dashboard.load_merged_history`` /
    ``where_to_buy_format._merge_price_points`` と同じ流儀。
    """
    seen: set[tuple[str, int]] = set()
    merged: list[dict[str, Any]] = []
    for lane in lanes:
        for pt in lane:
            key = (pt["ts"], pt["price"])
            if key in seen:
                continue
            seen.add(key)
            merged.append(pt)
    merged.sort(key=lambda r: r["ts"])
    return merged


def _price_history_parse_ts(ts: str) -> Optional[datetime]:
    """観測点の ``ts`` (ISO8601, ``Z`` 表記あり) を aware datetime にパースする。

    失敗したら None（呼び出し側でその点をスパーク描画から除外する）。
    """
    return parse_ts(ts)


def _price_history_empty_spark(width: int, height: int) -> dict[str, Any]:
    return empty_spark(ARTICLE_GEOM)


def _build_price_history_spark(points: list[dict[str, Any]], min_price: int, max_price: int,
                                width: int = _PRICE_HISTORY_SPARK_WIDTH,
                                height: int = _PRICE_HISTORY_SPARK_HEIGHT,
                                extend_to_dt: Optional[datetime] = None,
                                out_of_stock: Optional[list[dict[str, Any]]] = None) -> dict[str, Any]:
    """#5120: SVG スパークラインの座標・軸ラベル・観測ドット・凡例をテンプレの
    外 (Python) で計算する。``out_of_stock`` は #5130 項目2 の在庫切れ区間。
    """
    return build_spark(points, min_price, max_price, ARTICLE_GEOM, extend_to_dt,
                       out_of_stock=out_of_stock)


def _load_price_watch_latest(latest_path: pathlib.Path, asin: str) -> tuple[bool, Optional[str], Optional[int]]:
    """#5120 追補: ``data/price_watch/latest.json`` (40-price-watch.yml が毎日
    JST 05:23 に書く日次スナップショット) から、当該 ASIN を「今日も見た」か
    どうか・最終確認日・その時点の価格を返す。

    週次巡回レーン (price_history.py) は ``_DEDUPE_MIN_DAYS = 6`` により
    価格が動かない限り記録しない (=「週1巡回」のように見える) が、実際の
    取得自体は日次レーンが毎日行っている。latest.json はその日次取得の
    「最新1件」だけを ASIN ごとに持つ append-only でないスナップショットな
    ので、保存量を増やさずに「毎日見ている」ことを示せる。

    ファイルが無い/壊れている/当該 ASIN が items に無い場合は例外を投げず
    ``(False, None, None)`` にフォールバックし、テンプレは従来の「週1巡回」
    表記のままにする。読み込み自体の失敗 (壊れた JSON 等、ASIN 未収録とは
    別の異常) のときだけ warning を出す — 無言 skip が壊れた latest.json を
    ずっと放置する事態を防ぐため。

    ``latest_price`` (#5120 追補2) はグラフを最終確認日まで延長してよいかの
    判定材料。``p`` が欠けている/正の int でない (在庫切れ等) 場合は None
    にする — 呼び出し側はこれを「延長してはいけない」の合図として使う。

    Returns:
        (checked_daily, last_checked_date, latest_price) の tuple。
        ``last_checked_date`` は ``YYYY-MM-DD`` 文字列、無ければ None。
    """
    if not latest_path.exists():
        return False, None, None
    try:
        payload = json.loads(latest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        logger.warning("price_watch latest.json の読み込みに失敗 (%s): %s", latest_path, e)
        return False, None, None
    if not isinstance(payload, dict):
        return False, None, None
    items = payload.get("items")
    if not isinstance(items, dict):
        return False, None, None
    rec = items.get(asin) or items.get(asin.upper()) or items.get(asin.lower())
    if not isinstance(rec, dict):
        return False, None, None
    ts = rec.get("ts")
    # 日本時間の日付 (#12283。表の日付・在庫表と同じ)
    last_checked_date = _date_part(ts)
    price = rec.get("p")
    # bool は int のサブクラスなので明示的に弾く (price_overlay._int_or_none と同じ流儀)。
    latest_price = price if isinstance(price, int) and not isinstance(price, bool) and price > 0 else None
    return True, last_checked_date, latest_price


def _dedupe_price_history_table_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """#5120 追補: 表示用テーブルの行から「直前と日付・価格が両方一致」する
    行を間引く。

    週次レーンと日次レーンが同じ日に同じ価格を別々の時刻で記録すると、日付
    単位に丸めて表示するテーブルには完全に同じ行が2つ並ぶ (読者にはバグに
    見える)。SVG 側は秒解像度の ts をそのまま使うので座標は重ならず、この
    間引きは表示用テキストにしか影響しない — 座標・ドットは一切変更しない。
    同じ日でも価格が違う行 (日中の値動き) は意味のある情報なので残す。
    """
    deduped: list[dict[str, Any]] = []
    for row in rows:
        if deduped and deduped[-1]["date"] == row["date"] and deduped[-1]["price"] == row["price"]:
            continue
        deduped.append(row)
    return deduped


def _attach_price_history(data: dict[str, Any], price_history_root: pathlib.Path,
                          price_watch_root: Optional[pathlib.Path] = None,
                          price_watch_latest_path: Optional[pathlib.Path] = None) -> bool:
    """#2953 C案 (訂正版): 自前計測の価格履歴をゲート判定してテンプレコンテキスト
    ``data["price_history"]`` に添付する。

    2 レーン (週次 ``price_history_root`` / 日次 ``price_watch_root``) を
    マージして読む。``price_watch_root`` 省略時は週次のみ (後方互換)。
    ここが週次だけを読んでいた頃、``all_time_low`` は「/price/ ダッシュボードの
    判定と一致させる」と謳いながら、実際にはダッシュボード
    (``load_merged_history`` = マージ済み) と別の点列を見ていて一致していなかった。

    描画ゲート: 有効点 (source=amazon, price>0) が 3 点以上 かつ 最古〜最新の
    スパンが 14 日以上。蓄積開始 (2026-07-07) 直後はどの ASIN もスパン不足で
    ゲートを通らないのが正しい挙動 (安全なロールアウト)。ゲートを通らなければ
    ``data`` は一切変更しない (post.md.j2 は ``{% if price_history %}`` で
    未設定時は何も描画しない)。

    ``all_time_low`` = 直近計測値 (latest_price) が全履歴の最安値 (min_price)
    以下かどうか。/price/ ダッシュボードの判定 (build_price_dashboard.py
    ``evaluate_drop``: ``current_price <= min(全履歴)``) と一致させる。

    ``price_watch_latest_path`` (#5120 追補) は日次レーンの最新スナップショット
    ``data/price_watch/latest.json``。渡された場合、``checked_daily`` /
    ``last_checked_date`` を添付する。日次レーンは毎日 ASIN を取得している
    (2026-08-12 実績: requested 1962 / found 1890) が、記録側の
    ``_DEDUPE_MIN_DAYS = 6`` により jsonl への追記は間引かれる (取得は毎日、
    記録は間引き)。そのため jsonl の観測間隔だけを見ると「週1巡回」に見える
    が、それは記録頻度であって取得頻度ではない。latest.json はレーンごとの
    「最新1件」のみを持つ非 append-only なスナップショットなので、保存量を
    増やさずに「毎日見ている」事実を示せる。

    グラフの延長 (#5120 追補2): ``checked_daily`` かつ ``last_checked_date``
    が最終記録日より後、かつ latest.json の価格 (在庫切れ等で欠けていない
    こと) が最終記録の価格と一致するときだけ、階段線を最終確認日まで水平に
    延長する (「価格が変わったら必ず記録される」ため、最後の記録日から
    最終確認日まで同じ価格が続いたことは確定できる)。価格が欠けている
    (#5130 で別途起票済みの既知の欠陥) ASIN や、latest.json の価格が最終
    記録と食い違う (データ同期がずれている) ASIN は絶対に延長しない —
    延長は「確定していること」だけを主張するための機能であり、不確かな
    継続を主張してはいけない。

    ``span_days`` (#5120 追補3・追補4) は延長の有無によらず常に x軸ラベル
    (開始日〜終了日) とカレンダー日付ベースで一致させる (終端は延長適用時は
    最終確認日、そうでなければ最新の記録日)。本文の「過去N日間」と x軸は
    同じ窓を指しているので同じ数でなければならない。**ゲート判定
    (``_PRICE_HISTORY_MIN_SPAN_DAYS``) には絶対にこのカレンダーベースの値を
    使わない** — 記録ベースのスパンが 14 日未満のページが延長だけでゲートを
    通ってしまう事故を防ぐため、ゲート判定用の ``gate_span_days``
    (timestamp ベース) と表示用の ``span_days`` (カレンダー日付ベース) を
    明確に分けている。

    Returns:
        ゲートを通って添付したら True。
    """
    product = data.get("product") if isinstance(data.get("product"), dict) else None
    asin = product.get("asin") if product else None
    if not asin:
        return False
    points = _merge_price_points(
        _load_price_history_points(price_history_root, asin),
        _load_price_history_points(price_watch_root, asin) if price_watch_root is not None else [],
    )
    # 12-04 より前の行に混ざった中古の価格は新品の統計から外し、「新品なし」の
    # 区間として描く (legacy_used の docstring)。ゲートは外した後の点で判定する。
    points, legacy_used_oos = legacy_used.split_points(
        points, legacy_used.suspect_points(asin, price_history_root, price_watch_root))
    if len(points) < _PRICE_HISTORY_MIN_POINTS:
        return False
    # #5130 項目2: 在庫切れ観測は描画専用に別で読む (価格の統計には混ぜない)。
    # ゲート判定より後に読むのは、ゲートを通らないページで無駄な I/O をしないため。
    out_of_stock = _merge_out_of_stock_points(
        _load_out_of_stock_points(price_history_root, asin),
        _load_out_of_stock_points(price_watch_root, asin) if price_watch_root is not None else [],
        legacy_used_oos,
    )
    oldest_ts = points[0]["ts"]
    newest_ts = points[-1]["ts"]
    try:
        oldest_dt = datetime.fromisoformat(oldest_ts.replace("Z", "+00:00"))
        newest_dt = datetime.fromisoformat(newest_ts.replace("Z", "+00:00"))
    except ValueError:
        return False
    # #5120 追補3: これは描画ゲート専用の「記録ベースのスパン」。延長の有無に
    # 関わらず絶対にこの値のままにする。延長を混ぜると、記録が
    # _PRICE_HISTORY_MIN_SPAN_DAYS 未満のページが延長だけでゲートを通って
    # しまう事故になる (ゲート判定と表示用の値を明確に分ける)。
    # 時差の無い時刻は UTC とみなす (下の日本時間の日付の計算で、実行マシンの時刻帯に
    # 解釈されないように。2026-11-27 時点の記録はすべて時差付き。#12283)
    if oldest_dt.tzinfo is None:
        oldest_dt = oldest_dt.replace(tzinfo=timezone.utc)
    if newest_dt.tzinfo is None:
        newest_dt = newest_dt.replace(tzinfo=timezone.utc)
    gate_span_days = (newest_dt - oldest_dt).days
    if gate_span_days < _PRICE_HISTORY_MIN_SPAN_DAYS:
        return False

    # 2 レーンはそれぞれ「自分の前の記録から変わったとき」だけ書くので、週次が別の値段を書いた後に
    # 日次が元の値段を見ても記録が増えない (在庫切れの後に、前と同じ値段で戻ったときも同じ)。
    # カードに出している観測を最後の点に足し、「いま」をそろえる
    shown = (product.get("prices") or {}).get("amazon") or {}
    shown_dt = _price_history_parse_ts(shown.get("price_observed_at") or "")
    if (shown_dt is not None and shown_dt > newest_dt and shown.get("price")
            and (shown["price"] != points[-1]["price"]
                 or any((_price_history_parse_ts(pt["ts"]) or newest_dt) > newest_dt for pt in out_of_stock))
            and not _buy_entry_out_of_stock("amazon", shown)):
        newest_ts, newest_dt = shown["price_observed_at"], shown_dt
        points = [*points, {"ts": newest_ts, "price": shown["price"]}]

    prices = [pt["price"] for pt in points]
    min_price = min(prices)
    max_price = max(prices)
    min_price_point = next(pt for pt in points if pt["price"] == min_price)
    latest_price = points[-1]["price"]

    checked_daily = False
    last_checked_date: Optional[str] = None
    watch_latest_price: Optional[int] = None
    if price_watch_latest_path is not None:
        checked_daily, last_checked_date, watch_latest_price = _load_price_watch_latest(
            price_watch_latest_path, asin
        )

    # #5120 追補2: 階段線を最終確認日まで延長してよいかの判定。3条件すべて
    # 満たすときだけ延長する (詳細は docstring)。日付だけの比較で十分
    # (どちらも日本時間の YYYY-MM-DD なので文字列比較で安全。#12283)。
    # 延長先は最終確認日の日本時間の正午 (x 軸の目盛りも日本時間の日付で出す)。
    extend_to_dt: Optional[datetime] = None
    if (checked_daily and last_checked_date is not None
            and last_checked_date > (_date_part(newest_ts) or newest_ts[:10])
            and watch_latest_price is not None
            and watch_latest_price == latest_price):
        extend_to_dt = _price_history_parse_ts(f"{last_checked_date}T12:00:00+09:00")

    # #5120 追補3・追補4: 表示用 span_days は、延長の有無によらず常に
    # 「x軸ラベルと同じカレンダー日付どうしの引き算」で数える。ゲート判定
    # (_PRICE_HISTORY_MIN_SPAN_DAYS) には引き続き gate_span_days (timestamp
    # ベースの floor) しか使わない (このブロックより前で既に判定済み) —
    # ここを変えると描画されるページの集合が変わってしまう。
    #
    # 当初「延長しないページは記録ベースの (newest_dt - oldest_dt).days の
    # まま」にしていたが、それだと本文の「過去N日間」と x軸ラベル (calendar
    # date の文字列) の日数差が oldest_dt の時刻次第で最大1日ずれる
    # (実測で延長しないページの 188/503 件が該当)。本文と x軸は同じ窓を
    # 指しているのに数が違う、というのは #5120 で潰した「文章の窓とグラフの
    # 窓が別物」と同じ種類の不整合であり、x軸ラベルを追加した今回のPRで
    # 初めて読者に見える形になった以上、延長の有無によらず統一して閉じる。
    # #5130 項目2: 末尾在庫切れ (= 今も在庫切れ) のときはグラフの x 軸が最新の
    # 在庫切れ観測日まで伸びるので、本文の「過去N日間」も同じ窓を指すように
    # 合わせる。#5120 追補3・追補4 と同じ理由 (本文の窓と x 軸の窓は同じもの)。
    # なお extend_to_dt はここでは必ず None になる — latest.json の価格が欠けて
    # いる (= 在庫切れ) ASIN には延長の 3 条件が成立しないため。
    oos_tail_dt = None
    for pt in reversed(out_of_stock):
        dt = _price_history_parse_ts(pt["ts"])
        if dt is not None and dt > newest_dt:
            oos_tail_dt = dt
            break
    domain_end_dt = oos_tail_dt or (extend_to_dt if extend_to_dt is not None else newest_dt)
    # x 軸の目盛り (price_spark._format_axis_date) と同じ日本時間の日付どうしで数える (#12283)
    span_days = (domain_end_dt.astimezone(_JST_TZ).date() - oldest_dt.astimezone(_JST_TZ).date()).days

    # #5120 追補: 「N回計測しました」とは書かない。records (jsonl の行数) は
    # _DEDUPE_MIN_DAYS=6 の間引きを通った「記録数」であって「計測回数」では
    # ない (実際の計測は毎日行われ、records よりずっと多い)。一方
    # change_count = 隣接する記録間で価格が変わった回数 は、間引きの対象外
    # (値が変わったら経過日数によらず即記録される) なので記録から厳密に
    # 数えられる、確定的に言える唯一の「回数」。
    change_count = sum(
        1 for prev, cur in zip(points, points[1:]) if prev["price"] != cur["price"]
    )

    table_rows = _dedupe_price_history_table_rows(
        [{"date": _date_part(pt["ts"]) or pt["ts"][:10], "price": pt["price"], "ts": pt["ts"]} for pt in points]
    )
    # グラフをなぞる表示は表の日付を読む。同じ日に 2 回動いた日だけ、時刻も渡す
    for prev, cur in zip(table_rows, table_rows[1:]):
        if prev["date"] == cur["date"] and (at := _price_history_parse_ts(cur["ts"])):
            cur["at"] = at.astimezone(_JST_TZ).strftime("%Y-%m-%dT%H:%M")

    data["price_history"] = {
        # #5120: 直近12点への切り詰めをやめ、グラフの窓 = 文章の窓 (span_days /
        # min_price / max_price と同じ全履歴) にする。切り詰めていた頃は
        # 9.3% のページでグラフが文章より短い期間しか描かず、うち 3.6% は
        # 文中の最安値/最高値がグラフ上に存在しないという不整合があった。
        "points": [{"date": _date_part(pt["ts"]) or pt["ts"][:10], "price": pt["price"]} for pt in points],
        # #5120 追補: 表示用テーブルは日付単位に丸めるため、週次/日次2レーン
        # が同日に同じ価格を別時刻で記録すると完全重複行になる。表だけ
        # 間引く (座標・ドットは秒解像度のまま変更しない)。
        "table_rows": table_rows,
        "min_price": min_price,
        "min_price_date": _date_part(min_price_point["ts"]) or min_price_point["ts"][:10],
        "max_price": max_price,
        "latest_price": latest_price,
        "span_days": span_days,
        # #5130 項目3: 「🏅 過去最安値」バッジは「今の価格が過去最安」の主張なので、
        # 今も在庫切れ (= 今の価格が無い) ページでは立てない。latest_price は
        # 在庫があった最後の日の値であって現在値ではない。
        "all_time_low": latest_price <= min_price and oos_tail_dt is None,
        "spark": _build_price_history_spark(points, min_price, max_price,
                                            extend_to_dt=extend_to_dt,
                                            out_of_stock=out_of_stock),
        # #5130 項目3: 「直近の計測値は ¥X です」は、今も在庫切れなら嘘に近い
        # (X は在庫があった最後の日の値であって、今の値ではない)。テンプレが
        # 文言を切り替えられるように、末尾在庫切れかどうかとその観測日・在庫
        # メッセージを渡す。区間型 (既に復帰済み) は本文を変える必要が無いので
        # ここでは立てない — グラフの線種だけで足りる。
        "out_of_stock_now": oos_tail_dt is not None,
        "out_of_stock_since": (_date_part(points[-1]["ts"]) or points[-1]["ts"][:10])
        if oos_tail_dt is not None else None,
        "out_of_stock_checked_date": (_date_part(out_of_stock[-1]["ts"]) or out_of_stock[-1]["ts"][:10])
        if oos_tail_dt is not None else None,
        "out_of_stock_message": out_of_stock[-1]["availability"] if oos_tail_dt is not None else None,
        # #5120 追補: jsonl の記録間隔だけを見ると「週1巡回」に見えるが、
        # 日次レーンは毎日取得している (記録が _DEDUPE_MIN_DAYS で間引かれる
        # だけ)。latest.json でその事実を示せるページはラベル/注記を
        # 「毎日巡回」表記に切り替える。
        "checked_daily": checked_daily,
        "last_checked_date": last_checked_date,
        "change_count": change_count,
        # 最安値が 12-04 より前の極端な安値で、中古だったか確かめられないときの注記
        "legacy_condition_note": legacy_used.needs_legacy_note(points, min_price_point),
    }
    data["price_history"]["chart"] = price_chart.build(data["price_history"], oldest_dt, domain_end_dt)
    return True


def _amazon_snapshot_status(per_asin_root: pathlib.Path, asin: str) -> str:
    """per-ASIN snapshot の status ("gone" / "") を返す。

    fetch_amazon.refresh_article_snapshots (2026-07-07) が GetItems 応答から
    連続欠落した ASIN に status="gone" を書く。それ以外 (キー無し含む) は ""。
    """
    p = per_asin_root / asin / "amazon.json"
    if not p.exists():
        return ""
    try:
        snap = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return ""
    if not isinstance(snap, dict):
        return ""
    return snap.get("status") or ""


_AMAZON_TAG_RE = re.compile(r"[?&]tag=([\w-]+)")


def _apply_amazon_discontinued(
    data: dict[str, Any],
    per_asin_root: pathlib.Path,
    amazon_partner_tag: str = "",
) -> bool:
    """snapshot status=="gone" の ASIN を「Amazon 取り扱い終了」としてビルド時に
    反映する。記事 JSON には焼き込まない (焼き込みは後から判定改修が入ったとき
    全記事 backfill が必要になる — §4.7 youtube/news の轍)。

      - prices.amazon: discontinued=True / price=0 / url="" (404 リンクを出さない)
        / search_url=Amazon 検索 URL (アフィタグは旧 URL から継承)
      - best_price / best_platform を残存プラットフォームで再計算 (全滅なら 0
        → テンプレの最安値表示が消える)
      - 楽天/Yahoo にも直リンクが無ければ data["purchase_unavailable"]=True
        → テンプレ冒頭に販売終了 notice を出す

    呼び出しは _attach_market_prices の後 (楽天/Yahoo の band 検証は焼き込み
    済みの旧 Amazon 価格を anchor に使うため、ゼロ化はその後で行う)。
    """
    product = data.get("product") if isinstance(data.get("product"), dict) else None
    if not product:
        return False
    asin = product.get("asin")
    if not asin or _amazon_snapshot_status(per_asin_root, asin) != "gone":
        return False
    prices = product.setdefault("prices", {})
    if not isinstance(prices, dict):
        return False
    amazon = prices.get("amazon") if isinstance(prices.get("amazon"), dict) else {}
    old_url = amazon.get("url") or ""
    m = _AMAZON_TAG_RE.search(old_url)
    tag = m.group(1) if m else amazon_partner_tag  # post.md.j2 affiliate_url macro と同じ既定 (#5087)
    amazon["discontinued"] = True
    amazon["price"] = 0
    amazon["url"] = ""
    # 在庫/還元系バッジは現存しない出品の情報なので全て落とす
    amazon["availability"] = ""
    amazon["loyalty_points"] = 0
    amazon["savings_percentage"] = 0
    amazon["free_shipping"] = False
    name = product.get("name") or ""
    if name:
        amazon["search_url"] = (
            f"https://www.amazon.co.jp/s?k={urllib.parse.quote(name)}&tag={tag}")
    prices["amazon"] = amazon
    # Amazon が唯一の価格だったケースでは _recompute_best_price は candidates
    # 空で何もしないので、先に 0 に落としてから残存プラットフォームで再計算する。
    product["best_price"] = 0
    product["best_platform"] = ""
    _recompute_best_price(product)

    # 記事 JSON の product.amazon_review_url は使われないが、Jules が埋めて
    # いた場合に備えてビルド時コンテキストからは落とす (dp が 404 のため)。
    product.pop("amazon_review_url", None)
    # 参考ソース欄の自商品 dp リンクも 404 になるので除外 (件数表示は
    # sources|length なので自動で追従する)。
    sources = data.get("sources")
    if isinstance(sources, list):
        data["sources"] = [
            s for s in sources
            if not (isinstance(s, dict) and "amazon.co.jp" in (s.get("url") or "")
                    and asin in (s.get("url") or ""))]

    def _has_direct_link(entry: Any) -> bool:
        return (isinstance(entry, dict) and bool(entry.get("url"))
                and not entry.get("is_search"))

    if not (_has_direct_link(prices.get("rakuten"))
            or _has_direct_link(prices.get("yahoo"))):
        data["purchase_unavailable"] = True
    return True


# 読者向け本文に混じった生の ASIN コードを落とすための正規表現 (2026-08-09)。
# narrative.how_to_choose (#3203 v7 で追加された「選び分け」節) に
# 『ベーシックプラスセット』（B0BD3WZG32）のような Amazon 内部コードがそのまま出ており、
# 実測で公開 1913 ページ中 107 ページ・144 箇所が該当した。quality_gate の
# check_how_to_choose は「competitors.json に載っている ASIN か」を検査する封じ込め
# チェックで、**言及すること自体は許可**しているため、この表示は素通りしていた。
_INLINE_ASIN_RE = re.compile(r"\bB0[A-Z0-9]{8}\b")
_ASIN_WITH_LABEL_RE = re.compile(r"(?:ASIN\s*[:：]?\s*)?\bB0[A-Z0-9]{8}\b")
_PAREN_GROUP_RE = re.compile(r"[（(]([^（()）]*)[）)]")
_PAREN_FILLER_RE = re.compile(r"^[\s、,・]*(?:など|等)?[\s、,・]*$")


def _strip_inline_asin_codes(value: Any) -> Any:
    """本文テキストから生の ASIN コードを取り除く (str / list[str] 対応)。

    括弧ごと消してよいのは「括弧の中身が ASIN (と『など』等の助辞) だけ」のとき。
    括弧に商品名などの実質的な情報が入っている場合はコードだけ抜いて括弧は残す。
    文中に地の文として埋め込まれた裸のコード (「同じ 3 種セットの B0XXXXXXXX は…」)
    は、消すと日本語が壊れるのでここでは触らない (生成側で禁じるべき事象)。
    """
    if isinstance(value, list):
        return [_strip_inline_asin_codes(v) if isinstance(v, str) else v for v in value]
    if not isinstance(value, str) or "B0" not in value:
        return value

    def _clean_paren(m: re.Match[str]) -> str:
        inner = m.group(1)
        if not _INLINE_ASIN_RE.search(inner):
            return m.group(0)
        cleaned = _ASIN_WITH_LABEL_RE.sub("", inner)
        cleaned = re.sub(r"[:：]\s*(?=[\s、,・]|$)", "", cleaned)
        cleaned = re.sub(r"[ 　]{2,}", " ", cleaned).strip()
        if _PAREN_FILLER_RE.match(cleaned):
            return ""
        return f"（{cleaned}）"

    out = _PAREN_GROUP_RE.sub(_clean_paren, value)
    # 「迷宮ボール B0G4R9XVY6」のように閉じ鉤括弧の直前に置かれた形
    out = re.sub(r"[ 　]+\bB0[A-Z0-9]{8}\b(?=[」』])", "", out)
    # 括弧の外に出た「ASIN: B0XXXXXXXX」ラベル形
    out = re.sub(r"[ 　]*ASIN\s*[:：]\s*\bB0[A-Z0-9]{8}\b", "", out)
    return re.sub(r"[ 　]{2,}", " ", out).strip()


# #11926 項目 1: 冒頭 (narrative.lead) から金額を外し、価格は価格カードに任せる。
# 記事の書き手は冒頭に「価格は本記事執筆時点で Amazon が N 円と最も手頃で、…」と
# 生成時の価格を書く。価格カードは日次の観測値で更新されるが冒頭は凍結したままなので、
# 公開中の記事の約 3 分の 1 で冒頭の金額と価格カードが 5% 以上食い違い、
# 古い金額のまま「最安」「最も手頃」と言い切っていた (注記は 20% 以上のずれにしか出ない)。
#
# 文を「、」で句に分け、先頭から続く「金額・店の比較」の句を落とす。残りの句に
# 金額も店の名前も無ければ、それを文として残す (「…最も手頃で、木製の温かみも
# 評価されています。」→「木製の温かみも評価されています。」)。残した句の後ろに
# また金額の句が来る文は、途中で切ると文にならないので文ごと落とす。
_LEAD_YEN_RE = re.compile(r"[0-9０-９][0-9０-９,，]*\s*円|[￥¥]\s*[0-9０-９]")
_LEAD_PRICE_CLAUSE_RE = re.compile(
    r"[0-9０-９][0-9０-９,，]*\s*円|[￥¥]\s*[0-9０-９]|最安|手頃|価格|値段|横並び|同水準|"
    r"差額|価格差|[0-9０-９]円?差|お得|お買い得|一択|執筆時点|販売され|取り扱|取扱|"
    r"お求めやす|リーズナブル|コスパ|コストパフォーマンス|安く|安価|割安|在庫|"
    # 「ポイント」は買い物のポイントだけ (「安心できるポイントでした」の商品の話は残す)
    r"ポイント(?:還元|付与|進呈|アップ|バック|倍|圏|を加味|が?(?:貯ま|付く|つく))|還元|ショップ|買い回り|セール|送料|"
    r"サイト|通販|設定(?:でした|です)|入手|ポイント等|で選んで問題|"
    r"買いやす|購入でき|どちらを選んでも|負担が少な|"
    r"Amazon|amazon|アマゾン|楽天|Yahoo|ヤフー|プラットフォーム|他サイト|各サイト"
)
# 「Yahoo!ショッピング」の「!」で文を切らないよう、文の区切りは「。」と全角の「！？」だけ。
_LEAD_SENT_SPLIT_RE = re.compile(r"(?<=[。！？])")
# 手を入れる文: 金額がある文・「価格は」で始まる文・「最安」「最も手頃」と言い切る文
# (金額を書かずに「価格は Amazon が最も手頃で、…」とだけ書いた冒頭も古い言い切りになる)。
_LEAD_TARGET_RE = re.compile(
    r"[0-9０-９][0-9０-９,，]*\s*円|[￥¥]\s*[0-9０-９]|^\s*価格は|最安|最も手頃|"
    # 金額なしの「本記事執筆時点で Amazon にて販売されており、…」も生成時の販売状況の言い切り
    r"(?:執筆|確認|調査)時点"
)


def _body_has_price(data: dict[str, Any]) -> bool:
    """本文 (narrative の各節・editorial_comment・verdict) に金額が書かれているか (#11926)。"""
    parts: list[Any] = []
    nar = data.get("narrative")
    if isinstance(nar, dict):
        parts.extend(nar.values())
    parts.extend(data.get(k) for k in ("editorial_comment", "verdict"))
    blob = json.dumps(parts, ensure_ascii=False)
    return bool(_LEAD_YEN_RE.search(blob))


def _strip_lead_prices(lead: Any) -> Any:
    """冒頭の文から、生成時の金額と店の比較の句を取り除く (#11926)。"""
    if not isinstance(lead, str):
        return lead
    sents = _LEAD_SENT_SPLIT_RE.split(lead)
    if not any(_LEAD_TARGET_RE.search(s) for s in sents):
        return lead
    out: list[str] = []
    for sent in sents:
        if not sent.strip():
            continue
        if not _LEAD_TARGET_RE.search(sent):
            out.append(sent)
            continue
        body = sent.strip()
        end = body[-1] if body[-1] in "。！？" else ""
        clauses = (body[:-1] if end else body).split("、")
        i = 0
        while i < len(clauses) and _LEAD_PRICE_CLAUSE_RE.search(clauses[i]):
            i += 1
        rest = clauses[i:]
        if not rest or any(_LEAD_PRICE_CLAUSE_RE.search(c) for c in rest):
            continue
        kept = "、".join(rest).strip()
        if len(kept) < 8:
            continue
        out.append(kept + (end or "。"))
    return "".join(out).strip()


# navi-brain#241: 締め (narrative.closing) にも生成時の金額・「最安」の言い切りが残り、
# 同じページの価格カードと食い違う (例: 締めは「定価の6380円で最安値圏」・価格カードは 5,726 円)。
# 冒頭と同じ基準 (_LEAD_TARGET_RE) に当たる文を、句を削らずに文ごと落とす。冒頭のように
# 先頭の句だけ削ると「そちらでの購入をおすすめします。」のような指す先の無い文が残るため。
# 全部の文が落ちる記事は、節を空にせず固定文を 1 つ置く。
_CLOSING_ALL_DROPPED_TEXT = "価格と在庫は日々変わるので、購入前に下の価格比較で最新の値をご確認ください。"
# 締めだけに足す基準: 「最も安く」「1万円」「価格は同じ」の言い切りと、答えの文が落ちると
# 宙に浮く「どこで買うのが一番お得か」の前振り (購入先の話は価格カードに任せる)。
_CLOSING_EXTRA_TARGET_RE = re.compile(
    r"(?:最も|もっとも|一番)(?:安|お得)|どこで(?:買|購入)|"
    r"どの(?:サイト|プラットフォーム|ショップ|通販)で|購入先|"
    r"[0-9０-９][0-9０-９,，.]*\s*万\s*円|価格は(?:同じ|横並び|同水準|ほぼ)"
)
# 金額ではない「100円玉」「100円ショップ」は商品の話なので基準に当てない。
_CLOSING_NOT_PRICE_RE = re.compile(r"[0-9０-９]+\s*円(?:玉|ショップ|均一)")


def _is_closing_price_sentence(sent: str) -> bool:
    s = _CLOSING_NOT_PRICE_RE.sub(" ", sent)
    return bool(_LEAD_TARGET_RE.search(s) or _CLOSING_EXTRA_TARGET_RE.search(s))


def _drop_closing_price_sentences(closing: Any) -> Any:
    """締めの文から、生成時の金額・価格の言い切りを含む文を文ごと落とす (navi-brain#241)。"""
    return _drop_price_sentences(closing, _CLOSING_ALL_DROPPED_TEXT)


# navi-brain#241 の続き: 締め以外で生成時の金額が残る節にも同じ基準を掛ける (K 2026-12-08)。
# 全部の文が落ちた節は空にしてテンプレートに節ごと出さない (固定文は締めだけ)。
_PRICE_DROP_SECTIONS = ("gift_appeal", "how_to_choose", "why_this_product")


def _apply_story(data: dict[str, Any]) -> None:
    """読み物の本文 (story) がある記事は、それを本文にして narrative を出さない (navi-brain#287)。

    narrative は記事 JSON に残る (検査・集計が読む) が、ここで空にするので、テンプレートの各節にも
    JSON-LD にも出ない (ページに無い文を構造化データにだけ残さない)。
    """
    story = data.get("story")
    product = data.get("product")
    if not isinstance(story, dict) or not story.get("sections") or not isinstance(product, dict):
        return
    name = str(product.get("name") or "")
    # 最初の 1 節 (検索した人への答え) と残りは、ページの別の場所に出す (post.md.j2)
    data["story_lead_md"] = article_story.to_markdown({"sections": story["sections"][:1]}, name)
    data["story_rest_md"] = article_story.to_markdown({"sections": story["sections"][1:]}, name)
    data["story_md"] = article_story.to_markdown(story, name)
    data["narrative"] = {}
    if data.get("price_body_stale") and not _body_has_price(data):
        data["price_body_stale"] = False  # story の値段は日付つき (article_story が検査) なので、注記は要らない


def _compact_empty_paragraphs(narrative: Any) -> None:
    """_PRICE_DROP_SECTIONS の配列から空の段落を除く (全部空なら [] になり節ごと出ない)。"""
    if not isinstance(narrative, dict):
        return
    for k in _PRICE_DROP_SECTIONS:
        v = narrative.get(k)
        if isinstance(v, list):
            narrative[k] = [p for p in v if not (isinstance(p, str) and not p.strip())]


def _drop_price_sentences(
    value: Any, all_dropped_text: str | None = None, keep_positions: bool = False
) -> Any:
    """文字列 / 文の配列から、生成時の金額・価格の言い切りを含む文を文ごと落とす。

    all_dropped_text を渡すと、全部落ちたときにその 1 文を置く。渡さなければ空 ("" / [])。
    keep_positions=True なら、丸ごと落ちた段落を "" で残して配列の位置を保つ
    (内部リンクの提案は段落番号で指すため。挿入の後に _compact_empty_paragraphs で詰める)。
    """
    closing = value

    def _keep(text: str) -> str:
        return "".join(
            s for s in _LEAD_SENT_SPLIT_RE.split(text)
            if s.strip() and not _is_closing_price_sentence(s)
        ).strip()

    if isinstance(closing, str):
        if not any(_is_closing_price_sentence(s) for s in _LEAD_SENT_SPLIT_RE.split(closing)):
            return closing
        return _keep(closing) or (all_dropped_text or "")
    if isinstance(closing, list):
        texts = [c for c in closing if isinstance(c, str)]
        if not any(
            _is_closing_price_sentence(s) for t in texts for s in _LEAD_SENT_SPLIT_RE.split(t)
        ):
            return closing
        out: list[Any] = []
        for item in closing:
            if not isinstance(item, str):
                out.append(item)
                continue
            kept = _keep(item)
            if kept or keep_positions:
                out.append(kept)
        if all_dropped_text and not any(isinstance(c, str) and c for c in out):
            out.append(all_dropped_text)
        return out
    return closing


def _apply_amazon_unpriced(data: dict[str, Any], per_asin_root: pathlib.Path) -> bool:
    """最新 snapshot が価格を返さない ASIN の凍結価格を落とす (2026-08-09)。

    在庫切れ・一時的な取り扱い不可の出品は GetItems が価格を返さない。
    ``price_overlay`` は price>=1 を要求するので観測を採用せず、記事 JSON に凍結された
    **記事作成時の価格**がそのまま価格カードに残る。status="gone" ではないので
    ``_apply_amazon_discontinued`` にも掛からない。結果として「2ヶ月前の価格 +
    🔴在庫切れバッジ」が現在価格として出る (実データ 1900 件中 87 件、中央値 62 日)。

    価格が取れなかったのだから現在価格は不明である。0 に落として
    「取り扱い確認」表示に倒し、最安値の候補からも外す。availability と url は
    今回の snapshot 由来の事実なので残す (在庫切れバッジと「再入荷を確認」CTA)。

    ``_apply_amazon_discontinued`` と同じ理由で ``_attach_market_prices`` の **後**に
    呼ぶこと (楽天/Yahoo の band 検証が旧 Amazon 価格を anchor に使うため)。
    """
    product = data.get("product") if isinstance(data.get("product"), dict) else None
    if not product:
        return False
    asin = product.get("asin")
    if not asin:
        return False
    prices = product.get("prices")
    if not isinstance(prices, dict):
        return False
    amazon = prices.get("amazon")
    if not isinstance(amazon, dict):
        return False
    if amazon.get("discontinued"):
        return False  # 取り扱い終了は専用処理が済んでいる
    # overlay が観測を採用していれば price は最新。触らない。
    if amazon.get("price_observed_at"):
        return False
    try:
        frozen = int(amazon.get("price") or 0)
    except (TypeError, ValueError):
        frozen = 0
    if frozen <= 0:
        return False  # 既に「取り扱い確認」表示

    item = _load_per_asin_amazon(per_asin_root, asin)
    if item is None:
        return False  # snapshot 自体が無いなら現況を知らない。従来どおり据え置く
    try:
        observed_price = int(item.get("price") or 0)
    except (TypeError, ValueError):
        observed_price = 0
    if observed_price > 0:
        return False  # 価格は取れている (stale guard で弾かれただけ) ので据え置く

    amazon["price"] = 0
    product["best_price"] = 0
    product["best_platform"] = ""
    _recompute_best_price(product)
    return True


def _backfill_amazon_badges(
    data: dict[str, Any],
    raw_index: dict[str, dict[str, Any]],
    per_asin_root: pathlib.Path,
) -> None:
    """If prices.amazon is missing badge fields, copy them from the latest
    raw/amazon.json first, then fall back to the per-ASIN snapshot under
    data/raw/per_asin/<ASIN>/amazon.json. Existing values in the article win."""
    product = data.get("product") if isinstance(data.get("product"), dict) else None
    if not product:
        return
    asin = product.get("asin")
    if not asin:
        return

    sources: list[dict[str, Any]] = []
    raw_item = raw_index.get(asin)
    if raw_item:
        sources.append(raw_item)
    snap_item = _load_per_asin_amazon(per_asin_root, asin)
    if snap_item:
        sources.append(snap_item)
    if not sources:
        return

    prices = product.setdefault("prices", {})
    amazon = prices.setdefault("amazon", {})
    for field in BADGE_FIELDS:
        if amazon.get(field):
            continue
        for src in sources:
            val = src.get(field)
            if val:
                amazon[field] = val
                break


def _backfill_amazon_url(
    data: dict[str, Any],
    per_asin_root: pathlib.Path,
    amazon_partner_tag: str = "",
) -> bool:
    """記事 JSON の ``prices.amazon.url`` が空なら商品ページの URL を補う (navi-brain#211)。

    執筆時に Amazon の出品が取れなかった記事は url が空で固まる。価格・在庫は
    ``_apply_price_overlay`` が最新の観測で入れるので、価格カードが「￥11,000 リンクなし」になっていた。

    snapshot がその ASIN の商品ページの URL を持っているときだけ補う (Amazon に出品が
    あった証拠)。取り扱い終了の商品は ``_apply_amazon_discontinued`` が url を空にして
    いるので触らない。タグは snapshot のものを使わず、サイトの設定値を付ける。
    """
    product = data.get("product") if isinstance(data.get("product"), dict) else None
    if not product:
        return False
    asin = product.get("asin")
    prices = product.get("prices")
    amazon = prices.get("amazon") if isinstance(prices, dict) else None
    if not asin or not isinstance(amazon, dict) or amazon.get("url") or amazon.get("discontinued"):
        return False
    item = _load_per_asin_amazon(per_asin_root, asin)
    if not item or f"/dp/{asin}" not in str(item.get("url") or ""):
        return False
    url = f"https://www.amazon.co.jp/dp/{asin}/"
    amazon["url"] = f"{url}?tag={amazon_partner_tag}" if amazon_partner_tag else url
    # 商品ページの URL になったので「検索リンク」の印を外す (残すと購入ボタンの行き先に選ばれない)
    amazon["is_search"] = False
    return True


# #4007: 本文 (Jules 生成テキスト) の 99.4% が価格リテラルを含むため、カード価格を
# 日次化すると乖離が大きいものは本文と目視で矛盾する。この割合を超えたら注記を出す。
_PRICE_BODY_STALE_PCT = 0.20


def _apply_price_overlay(
    data: dict[str, Any],
    watch_index: dict[str, price_overlay.PriceObservation],
    per_asin_root: pathlib.Path,
) -> str | None:
    """``product.prices.amazon`` の価格・在庫・割引率を最新観測で上書きする (#4007)。

    記事 JSON の Amazon 価格は記事生成時のまま凍結しており (``_backfill_amazon_badges``
    は BADGE_FIELDS しか埋めず、しかも既存値が勝つ)、2026-07-26 の実測では比較可能
    1499 件のうち 45% が現在価格とズレていた。楽天/Yahoo は ``_attach_market_prices``
    が matched JSON (日次) で毎ビルド上書きしているため、Amazon だけが凍結して
    「最安」表示が 109 件で反転していた。

    price_watch (日次) → per_asin (週次) の優先順は price_overlay に一本化してある。
    本関数は ``_attach_market_prices`` (末尾で ``_recompute_best_price`` を呼ぶ) より
    **前**に呼ぶこと。それで最安バッジ・front matter・JSON-LD の AggregateOffer まで
    同じ観測で整合する。

    戻り値は採用した観測の source ("price_watch" / "per_asin")。観測が無ければ None
    (記事 JSON の値をそのまま使う = 従来挙動のまま fail-soft)。
    """
    product = data.get("product") if isinstance(data.get("product"), dict) else None
    if not product:
        return None
    asin = product.get("asin")
    if not asin:
        return None

    obs = price_overlay.resolve(
        asin, watch_index=watch_index, per_asin_root=per_asin_root
    )
    if obs is None:
        return None

    prices = product.setdefault("prices", {})
    amazon = prices.get("amazon")
    if not isinstance(amazon, dict):
        amazon = {}
        prices["amazon"] = amazon

    frozen_price = amazon.get("price")
    price_overlay.apply_to_amazon_entry(amazon, obs)
    if obs.used_price is not None and product.get("best_platform") in ("Amazon", "", None):
        # 新品の出品が無く中古だけ。記事に凍結された Amazon の最安値を残すと、
        # 他のショップに価格が無いとき _recompute_best_price が何もせず
        # JSON-LD やスコアに旧新品価格が出る。落としてから _attach_market_prices で
        # 残ったショップから計算し直す。
        product["best_price"] = 0
        product["best_platform"] = ""

    # 本文中の価格リテラル (執筆時点の価格 = 上書き前の値) との乖離判定。
    try:
        old = int(frozen_price or 0)
    except (TypeError, ValueError):
        old = 0
    new = obs.price or 0
    if old > 0 and new > 0 and abs(new - old) / old >= _PRICE_BODY_STALE_PCT:
        data["price_body_stale"] = True

    return obs.source


def _normalize_price_entries(data: dict[str, Any]) -> None:
    """prices.<store> に price キーを必ず持たせる (#3030 / #3195)。

    テンプレートは StrictUndefined で product.prices.amazon.price を直接読むため、
    キーが欠けていると記事 1 本が丸ごとレンダリング失敗し、ページが生成されない。
    それでも article_index には ASIN が載るので competitor カードだけが残り、
    存在しない /products/<asin>/ への内部リンク 404 になる (site-audit r3 の実例)。

    Amazon 取り扱いの無い商品 (楽天/Yahoo のみ) では prices に amazon キーが無く、
    _backfill_amazon_badges が badge 用の空 dict を作るため price が欠ける。
    price=0 はテンプレート側が「取り扱い確認」表示として正しく処理できる。
    """
    product = data.get("product") if isinstance(data.get("product"), dict) else None
    if not product or not isinstance(product.get("prices"), dict):
        return
    for key in ("amazon", "rakuten", "yahoo"):
        entry = product["prices"].get(key)
        if isinstance(entry, dict):
            entry.setdefault("price", 0)


# #4007 follow-up 1: 楽天/Yahoo の quality gate 定数・判定ロジックは
# scripts/market_prices.py へ移設し、build_feature_lists.py / build_category_hubs.py
# とロジックを共有する (コピー drift #2723 の再発防止)。ここではモジュール属性名を
# 既存のまま維持するだけの薄いエイリアス。scripts/analyze_threshold_relaxation.py /
# scripts/fetch_cross_search.py が ``build_post._matched_passes_quality`` を、
# scripts/tests/test_market_quality_gate.py が ``build_post._MARKET_*`` を直接
# import/assert しているため、この属性名は変更しない。
_MARKET_PRICE_BAND_LOW = market_prices.PRICE_BAND_LOW
_MARKET_PRICE_BAND_HIGH = market_prices.PRICE_BAND_HIGH
_MARKET_PRICE_BAND_EXTREME = market_prices.PRICE_BAND_EXTREME
_MARKET_COVERAGE_RATIO = market_prices.COVERAGE_RATIO
_MARKET_GENERIC_TOKENS = market_prices.GENERIC_TOKENS
_normalize_for_match = market_prices._normalize_for_match
_is_model_number = market_prices._is_model_number
_descriptor_hits_title = market_prices._descriptor_hits_title
_load_matched_index = market_prices.load_matched_index


def _load_store_offers(path: pathlib.Path) -> dict:
    """data/raw/store_offers.json の {ASIN: {店: 記録}}。無い・壊れているときは空。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    items = data.get("items") if isinstance(data, dict) else None
    return items if isinstance(items, dict) else {}


def _load_query_intent_map(path: pathlib.Path) -> dict[str, str]:
    """data/analytics/query_intent.json (A-7, #1980) から
    ``/products/<asin>/`` page path → 主要検索意図 ("commercial"/"informational") の
    dict を返す。navigational や検出外ページ、ファイル不在・空・parse 失敗は無視し
    空 dict を返す (呼び出し側は必ず現行レイアウトへ fallback する)。
    """
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}
    out: dict[str, str] = {}
    for row in payload.get("detected", []) if isinstance(payload, dict) else []:
        if not isinstance(row, dict):
            continue
        page = row.get("page")
        intent = row.get("dominant_intent")
        if not page or intent not in ("commercial", "informational"):
            continue
        page_path = urllib.parse.urlparse(page).path.lower()
        if page_path:
            out[page_path] = intent
    return out


def _load_canonical_overrides(path: pathlib.Path) -> dict[str, str]:
    """data/analytics/canonical_overrides.json (A-3 query cannibalization 統合,
    epic #1356) から ``/products/<asin>/`` page path → 統合先 canonical URL の
    dict を返す。カニバリ Issue (#2370 等) で「弱い方の記事を主役 URL へ
    canonical 集約する」と編集判断した場合に、front matter の canonicalURL
    (build_post.py が毎回再生成しても失われないよう data-driven にしたもの) を
    決めるために使う。ファイル不在・空・parse 失敗は無視し空 dict を返す
    (呼び出し側は自己 canonical のまま = 現行挙動へ fallback する)。
    """
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}
    out: dict[str, str] = {}
    for row in payload.get("overrides", []) if isinstance(payload, dict) else []:
        if not isinstance(row, dict):
            continue
        page = row.get("page")
        canonical = row.get("canonical")
        if not page or not canonical:
            continue
        page_path = urllib.parse.urlparse(page).path.lower()
        if page_path:
            out[page_path] = canonical
    return out


# Phase 2 quality gate 本体は market_prices.matched_passes_quality に移設済み
# (#4007 follow-up 1)。ここは属性名を維持するだけのエイリアス。
_matched_passes_quality = market_prices.matched_passes_quality


# #6822: 未突合時の検索フォールバック URL もアフィリエイト経由にする。
#
# 突合できた商品 (2,014/2,412 = 83.5%) は fetch_rakuten.py / fetch_yahoo.py が
# API の公式パラメータ (affiliateId / affiliate_type=vc) でアフィリエイト済み URL を
# 受け取るため既に収益化されている。一方、突合できなかった約 398 件 (16.5%) には
# ここで組む素の検索 URL がそのまま出ており、2026-09-09 の本番層別サンプルでは
# 楽天側が 7/7 で 1 件もアフィリエイトを通っていなかった。
#
# ID の SSOT は #5087 の amazonPartnerTag と同じく **commit 済みの config.toml**。
# build_post.py は secret の無い配信ビルド (.gitlab-ci.yml の pages ジョブ) で走るため、
# secret を SSOT にすると本番でだけ黙って素の URL に落ちる — 今回直している欠陥と
# 同型の退行になる。いずれの ID も公開ページの HTML に元から出ている公開
# トラッキング ID なので秘匿する意味は無い。secret は任意のオーバーライドとして残す。
_RAKUTEN_AFFILIATE_BASE = "https://hb.afl.rakuten.co.jp/hgc/"
_VC_REFERRAL_BASE = "https://ck.jp.ap.valuecommerce.com/servlet/referral"


def _load_committed_affiliate_param(
    param_name: str, hugo_config_path: pathlib.Path = _HUGO_CONFIG_DEFAULT
) -> str:
    """``hugo/config.toml`` の ``[params].<param_name>`` を読む (#6822)。

    値が取れない場合は空文字を返す。**例外で落とさない。**

    初版では ``_load_committed_amazon_partner_tag`` に倣って例外を投げていたが、
    build_post.py は記事ごとに例外を握り潰して次へ進む実装のため、
    「``Error processing <file>`` をログに出しつつ **全記事を捨てて exit 0**」
    という挙動になっていた (CI で 15 件 fail して発覚)。
    素の URL を出す (= 収益の取りこぼし) よりも、記事が丸ごと消えてビルドが
    緑のままになる方がはるかに危険なので、実行時は縮退させる。

    「ID が設定されていること」は実行時ではなく **CI で保証する** —
    ``test_build_post_search_fallback_affiliate`` の
    ``test_committed_ssot_is_present_in_config`` が全 PR で config.toml を検査する。
    ログの警告は 1 日 57 件の PR に埋もれて誰も読まないので、防御をそこに置かない。
    """
    if not hugo_config_path.exists():
        return ""
    try:
        with hugo_config_path.open("rb") as f:
            config = tomllib.load(f)
    except tomllib.TOMLDecodeError:
        return ""
    params = config.get("params")
    value = params.get(param_name) if isinstance(params, dict) else None
    return value if isinstance(value, str) and value else ""


def _resolve_affiliate_param(secret_name: str, param_name: str) -> str:
    value = get_secret(secret_name)
    if value:
        return value
    return _load_committed_affiliate_param(param_name)


def _build_rakuten_search_url(query: str) -> str:
    """楽天の検索結果ページへのアフィリエイトリンクを組む (#6822)。

    楽天アフィリエイトは商品ページ以外の任意の URL へのリンク作成を認めている
    (公式ガイド「商品・ショップページ以外にもお気に入りのジャンルや企画特集
    ページなどの様々なページ (URL) へのリンクが作成できます」)。
    """
    raw = f"https://search.rakuten.co.jp/search/mall/{urllib.parse.quote(query)}/"
    affiliate_id = _resolve_affiliate_param("RAKUTEN_AFFILIATE_ID", "rakutenAffiliateId")
    if not affiliate_id:
        logger.warning(
            "rakutenAffiliateId 未設定 (#6822): 検索フォールバックを素の URL で出力する"
        )
        return raw
    return f"{_RAKUTEN_AFFILIATE_BASE}{affiliate_id}/?pc={urllib.parse.quote(raw, safe='')}"


def _build_yahoo_search_url(query: str) -> str:
    """Yahoo! の検索結果ページへのバリューコマース経由リンクを組む (#6822)。

    形式は ``fetch_yahoo.build_vc_affiliate_url_fallback`` と同じ MyLink 形式。
    あちらは fetch 時に secret から組むが、こちらはレンダリング時なので
    config.toml の SSOT を使う。
    """
    raw = f"https://shopping.yahoo.co.jp/search?p={urllib.parse.quote(query)}"
    sid = _resolve_affiliate_param("VALUECOMMERCE_SID", "valuecommerceSid")
    pid = _resolve_affiliate_param("VALUECOMMERCE_PID", "valuecommercePid")
    if not sid or not pid:
        logger.warning(
            "valuecommerceSid/Pid 未設定 (#6822): 検索フォールバックを素の URL で出力する"
        )
        return raw
    return f"{_VC_REFERRAL_BASE}?sid={sid}&pid={pid}&vc_url={urllib.parse.quote(raw, safe='')}"


# 出典のリンクの出し分け (#12830 の水平展開)。出典の欄から紹介料の入らない店や
# 価格比較サイトへ飛ぶと、読者がそこで比べて買い、ページ (購入ボタン) に戻ってこない
# (2026-12-09 の実ビルドで kakaku.com 776 件・ヨドバシ 534 件・ビックカメラ 299 件)。
# 出典の名前は残し (根拠は消さない)、リンクだけを外す。
# 楽天・Yahoo!ショッピングの商品ページは、素の URL のままだと紹介料が入らないので
# 紹介リンクで包む (楽天は任意の URL を包める。Yahoo は MyLink)。
SOURCE_PRICE_COMPARE_HOSTS = frozenset({"kakaku.com"})
# 他人のタグが付いているかもしれない短縮リンクと、閉じたモールはリンクを外す
SOURCE_UNLINK_HOSTS = frozenset({
    "amzn.to", "amzn.asia", "paypaymall.yahoo.co.jp",
    # source_sites.RETAIL_SITE_HOSTS に足すと品質ゲートの「非販売の出典」の数え方まで変わるので、
    # 表示だけのこちらに置く。足すのは読者がそのまま買いに行きそうな国内の大きな通販だけ。
    # 専門店・小さな店・海外の店は、読者が記載を確かめられるようリンクを残す (K 2026-12-29)
    "dshopping.docomo.ne.jp",
})


@functools.lru_cache(maxsize=None)
def _source_affiliate_param(secret_name: str, param_name: str) -> str:
    """出典ごとに config.toml を読み直さないよう、ビルド中は 1 回だけ解決する。"""
    return _resolve_affiliate_param(secret_name, param_name)


def source_link(url: str | None) -> dict[str, Any] | None:
    """出典の URL を、表示に使う URL と「紹介リンクか」に振り分ける。

    戻り値が None ならリンクを出さない (名前だけ)。Amazon のタグは post.md.j2 の
    affiliate_url マクロが付けるので、ここでは affiliate=True だけ返す。
    """
    if not url or not isinstance(url, str):
        return None
    host = source_sites.host_of(url)
    if not host:
        return {"url": url, "affiliate": False}
    if source_sites.host_in(host, SOURCE_UNLINK_HOSTS) or source_sites.is_unusable(url):
        return None
    if (source_sites.host_in(host, frozenset({"hb.afl.rakuten.co.jp", "valuecommerce.com"}))
            or source_sites.host_in(host, frozenset({"amazon.co.jp"}))):
        return {"url": url, "affiliate": True}
    if source_sites.host_in(host, frozenset({"rakuten.co.jp"})):
        affiliate_id = _source_affiliate_param("RAKUTEN_AFFILIATE_ID", "rakutenAffiliateId")
        if not affiliate_id:
            return None
        return {"url": f"{_RAKUTEN_AFFILIATE_BASE}{affiliate_id}/?pc={urllib.parse.quote(url, safe='')}",
                "affiliate": True}
    if source_sites.host_in(host, frozenset({"shopping.yahoo.co.jp"})):
        sid = _source_affiliate_param("VALUECOMMERCE_SID", "valuecommerceSid")
        pid = _source_affiliate_param("VALUECOMMERCE_PID", "valuecommercePid")
        if not sid or not pid:
            return None
        return {"url": f"{_VC_REFERRAL_BASE}?sid={sid}&pid={pid}&vc_url={urllib.parse.quote(url, safe='')}",
                "affiliate": True}
    if source_sites.is_retail(host) or source_sites.host_in(host, SOURCE_PRICE_COMPARE_HOSTS):
        return None
    return {"url": url, "affiliate": False}


_SEARCH_URL_BUILDERS = {
    "rakuten": _build_rakuten_search_url,
    "yahoo": _build_yahoo_search_url,
}


def _attach_market_prices(
    data: dict[str, Any],
    rakuten_index: dict[str, dict[str, Any]],
    yahoo_index: dict[str, dict[str, Any]],
    stale_cutoff: datetime | None = None,
) -> None:
    """``product.prices.{rakuten,yahoo}`` を matched JSON で検証/上書きする。

    優先順位:
      1. matched JSON に entry があり Phase 2 ガード (価格帯 + 検索語 overlap)
         を通過 → ``verified=True`` で **matched データを採用** (Jules の値を
         上書き)。これが「決定論的に同一商品と判定済み」の唯一の正規ソース。
      2. matched は無いが Jules が price/url を埋めている → そのまま残す。
         ただし ``verified=False`` と検索フォールバック ``search_url`` を付与
         し、テンプレ側で「※確度低」バッジ + 検索リンクを表示する。
      3. matched も Jules 由来も無い → 既存挙動 (テンプレが「取り扱い確認」)。

    最後に ``product.best_price`` / ``product.best_platform`` を全プラット
    フォーム最安で再計算する。

    #12305: matched に ``_gone_at`` (商品ページが消えた) があれば、記事に写された価格も
    使わず検索リンクにする。確認日が ``stale_cutoff`` より古い matched は、金額を出さず
    (price=0・``stale=True``) 商品ページへのリンクだけ残す (K の決定・案 1)。
    """
    product = data.get("product") if isinstance(data.get("product"), dict) else None
    if not product:
        return
    asin = product.get("asin")
    if not asin:
        return

    prices = product.setdefault("prices", {})
    amazon_entry = prices.get("amazon") if isinstance(prices.get("amazon"), dict) else None
    amazon_price = 0
    if amazon_entry:
        try:
            amazon_price = int(amazon_entry.get("price") or 0)
        except (TypeError, ValueError):
            amazon_price = 0

    product_name = product.get("name") or ""
    # ピース数ガード (#9244) は切り詰めた name ではなく Amazon の題名全体で見る
    amazon_title = product.get("name_full") or product_name
    hidden_shop = False  # 消えた・古いで金額を外したショップがあったか (#12305)

    for key, index in (("rakuten", rakuten_index), ("yahoo", yahoo_index)):
        existing = prices.get(key) if isinstance(prices.get(key), dict) else None
        matched = index.get(asin)
        if market_prices.is_unusable(matched):
            hidden_shop = True
            # 商品ページが消えた・中古等の出品だった。記事に写された URL もたいてい
            # 同じ出品なので使わない
            builder = _SEARCH_URL_BUILDERS.get(key)
            search_url = builder(product_name) if (product_name and builder) else ""
            prices[key] = {"price": 0, "url": search_url, "is_search": True}
            continue
        matched_ok = bool(matched) and _matched_passes_quality(
            matched, amazon_price, amazon_title=amazon_title
        )

        if matched_ok:
            try:
                mprice = int(matched.get("price") or 0)
            except (TypeError, ValueError):
                mprice = 0
            stale = market_prices.is_stale(matched, stale_cutoff)
            hidden_shop = hidden_shop or stale
            prices[key] = {
                "price": 0 if stale else mprice,
                "url": matched.get("url") or "",
                "title": matched.get("title") or "",
                "is_search": False,
                "verified": True,
                "stale": stale,
                # 金額を出さないときは、同じ時点の在庫・送料・あす楽のバッジも出さない
                "availability": None if stale else matched.get("availability"),
                "free_shipping": None if stale else matched.get("free_shipping"),
                "asuraku": None if stale else matched.get("asuraku"),
                # この価格を取った日。_refreshed_at は fetch_cross_search.py が照合を
                # やり直したときと、refresh_shop_prices.py が確かめ直したときに書く。
                # 金額を出さない (stale) ときは日付も出さない
                "checked_at": None if stale else _date_part(matched.get("_refreshed_at")),
            }
            continue

        existing_price = 0
        if existing:
            try:
                existing_price = int(existing.get("price") or 0)
            except (TypeError, ValueError):
                existing_price = 0
        existing_extreme = (
            amazon_price > 0 and existing_price > 0 and (
                existing_price > amazon_price * _MARKET_PRICE_BAND_EXTREME
                or existing_price < amazon_price / _MARKET_PRICE_BAND_EXTREME
            )
        )
        # 記事側に焼き込まれたリンクが別の ASIN の出品ページなら、外れ値と同じく捨てる
        # (誤照合の URL を Jules が写したもの。#9244)。別の商品と確かめた出品も同じ
        if existing and market_prices.is_other_product_link(existing.get("url") or "", asin):
            existing_extreme = True
            hidden_shop = True
        # 照合先が別の商品 (品番違いのレゴなど) で、記事のリンクもその同じ出品を写したものなら、同じく捨てる
        if (
            existing and matched
            and (market_prices.other_product_conflict(matched, amazon_title)
                 # 商品名だけの照合で、同じ商品と確かめていない出品 (listing_review.py) も同じ
                 or market_prices.is_held_for_review(matched))
            and market_prices.same_listing(existing.get("url") or "", matched.get("url") or "")
        ):
            existing_extreme = True
            hidden_shop = True  # 捨てた価格が best_price に残らないようにする

        if existing and not existing_extreme and (existing.get("price") or existing.get("url")):
            # Jules-supplied data with no deterministic cross-check. Keep it
            # so we don't lose the (often correct, sometimes wrong) link, but
            # flag it as unverified so the template can render a 確度低 badge
            # plus a fallback search URL.
            existing["verified"] = existing.get("verified", False)
            existing.setdefault("is_search", False)
            if product_name and not existing.get("search_url"):
                builder = _SEARCH_URL_BUILDERS.get(key)
                if builder:
                    existing["search_url"] = builder(product_name)
            prices[key] = existing
            continue

        # Final fallback: matched failed, and either no Jules-supplied data or
        # an extreme price outlier we just discarded. Render a search-mode
        # entry so the template shows a 楽天/Yahoo!で検索 button pointing at
        # the product name instead of an empty 取り扱い確認 / リンクなし cell.
        if product_name:
            builder = _SEARCH_URL_BUILDERS.get(key)
            if builder:
                prices[key] = {
                    "price": 0,
                    "url": builder(product_name),
                    "is_search": True,
                }

    if hidden_shop:
        # 外したショップが最安だったとき、_recompute_best_price は候補が空だと何もしない
        # ので古い最安値 (記事の凍結値) が JSON-LD などに残る。先に 0 に落としてから
        # 残ったショップで計算し直す (_apply_amazon_discontinued と同じ型)
        product["best_price"] = 0
        product["best_platform"] = ""
    _recompute_best_price(product)


def _recompute_best_price(product: dict[str, Any]) -> None:
    """全プラットフォーム最安を ``product.best_price`` / ``best_platform`` に反映。

    在庫のあるサイトがあれば、その中の最安にする。全部在庫切れのときだけ在庫切れも
    含める (知育スコアの価格 score_calculator と同じ規則)。在庫切れの Amazon の
    価格を「最安」と強調すると、在庫のある楽天より目立って買えないカードへ誘う
    (2026-12-06 実例: B004KUEHDW。在庫切れの観測で週次の価格を添えるようになって増えた)。
    """
    prices = product.get("prices")
    if not isinstance(prices, dict):
        return
    labels = (("amazon", "Amazon"), ("rakuten", "楽天市場"), ("yahoo", "Yahoo!ショッピング"))
    candidates: list[tuple[int, str]] = []
    in_stock: list[tuple[int, str]] = []
    for key, label in labels:
        entry = prices.get(key)
        if not isinstance(entry, dict):
            continue
        try:
            p = int(entry.get("price") or 0)
        except (TypeError, ValueError):
            p = 0
        if p > 0:
            candidates.append((p, label))
            if not _buy_entry_out_of_stock(key, entry):
                in_stock.append((p, label))
    # 価格カードの「最安」印は価格の一致で付くので、在庫のある最安と同額の在庫切れカードにも
    # 付いてしまう。在庫のある最安があるときは在庫切れのカードに付けない目印 (post.md.j2)
    product["best_in_stock"] = bool(in_stock)
    if not candidates:
        return
    best = min(in_stock or candidates, key=lambda x: x[0])
    product["best_price"] = best[0]
    product["best_platform"] = best[1]


# navi-brain#165 T3/T4: 購入ボタン (.buy-box) の行き先と、💴 価格の節の見出し・導入文。
# サイト一覧・在庫/価格の判定は buy_offer_rules (知育スコアの内訳と共有)。


def _resolve_buy_offer(data: dict[str, Any]) -> dict[str, Any]:
    """記事の購入ボタン (.buy-box) をどこへ向けるかと、💴 価格の節の見出し・導入文を決める。

    主ボタン (primary) は 1 つだけ:
      1. 価格があり、販売終了・在庫切れ・検索リンク・同一商品と未確認 (verified=False)
         のどれでもないサイトのうち最安 (kind="cheapest"。金額を持つ)
      2. 無ければ Amazon の商品ページ (kind="direct")
      3. それも無ければ検索リンク (kind="search"。控えめな見た目で出す)
    purchase_unavailable (3 サイトとも販売ページが無い) の記事にはアフィリエイトの
    ボタンを出さない (unavailable=True。テンプレは「類似のおすすめ ↓」だけにする)。

    product.best_price は未確認の価格も最安に数えるので、ボタンの行き先には使わない。
    """
    product = data.get("product") if isinstance(data.get("product"), dict) else {}
    prices = product.get("prices") if isinstance(product.get("prices"), dict) else {}

    entries: dict[str, dict[str, Any]] = {}
    for key, _label, _short in _BUY_SITES:
        entry = prices.get(key)
        entries[key] = entry if isinstance(entry, dict) else {}

    def _direct(key: str) -> bool:
        return _buy_entry_is_direct(entries[key])

    eligible: list[tuple[int, int, str]] = []
    for order, (key, _label, _short) in enumerate(_BUY_SITES):
        e = entries[key]
        price = _buy_entry_price(e)
        if price > 0 and _direct(key) and not _buy_entry_out_of_stock(key, e):
            eligible.append((price, order, key))

    labels = {key: label for key, label, _short in _BUY_SITES}
    primary: dict[str, Any] | None = None
    if eligible:
        price, _order, key = min(eligible)
        # checked_at: 冒頭の「最安値 ￥… (ショップ・YYYY-MM-DD 時点)」の日付。
        # そのショップの価格を取った日を出す (Amazon の日付を楽天の価格に付けない)
        primary = {"site": key, "label": labels[key], "url": entries[key]["url"],
                   "price": price, "kind": "cheapest", "text": f"{labels[key]}で見る",
                   "checked_at": _price_checked_on(key, entries[key])}
    elif _direct("amazon"):
        oos = _buy_entry_out_of_stock("amazon", entries["amazon"])
        primary = {"site": "amazon", "label": "Amazon", "url": entries["amazon"]["url"],
                   "price": 0, "kind": "direct",
                   "text": "Amazonで再入荷を確認" if oos else "Amazonで見る"}
    else:
        search = [("amazon", entries["amazon"].get("search_url"))]
        # 楽天/Yahoo は検索モードの url か、未確認の出品に付けた検索の search_url
        search += [(k, entries[k].get("url") if entries[k].get("is_search")
                    else entries[k].get("search_url")) for k in ("rakuten", "yahoo")]
        for key, url in search:
            if url:
                primary = {"site": key, "label": labels[key], "url": url, "price": 0,
                           "kind": "search", "text": f"{labels[key]}で検索"}
                break

    others = [
        {"site": key, "label": label, "url": entries[key]["url"]}
        for key, label, _short in _BUY_SITES
        if (primary is None or key != primary["site"]) and _direct(key)
        and not _buy_entry_out_of_stock(key, entries[key])
    ]

    # T5: 価格カードに金額が出るサイト (price>0 かつ販売終了でない) の数で見出しを決める。
    priced = [key for key, _label, _short in _BUY_SITES if _buy_entry_is_priced(entries[key])]
    return {
        "unavailable": bool(data.get("purchase_unavailable")),
        "primary": primary,
        "others": others,
        "price_site_count": len(priced),
    }


def _price_gauge(data: dict[str, Any], asin: str | None, price_watch_dir: pathlib.Path,
                 price_history_dir: pathlib.Path, last_stock: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """買い時の目盛り (navi-brain#293)。Amazon で新品を今買える品だけ。それ以外は従来の 1 行のまま。"""
    prices = (data.get("product") or {}).get("prices")
    entry = prices.get("amazon") if isinstance(prices, dict) else None
    if not asin or not isinstance(entry, dict) or (data.get("buy_offer") or {}).get("unavailable"):
        return None
    if not _buy_entry_is_direct(entry) or _buy_entry_out_of_stock("amazon", entry):
        return None
    gauge = decide_panel.price_gauge(
        build_price_dashboard.load_merged_history(asin, price_watch_dir, price_history_dir),
        _buy_entry_price(entry), _price_checked_on("amazon", entry))
    if gauge is None:
        return None
    gauge["stock"] = price_box.stock_note(entry, last_stock, gauge["checked_on"])
    offer = data["buy_offer"]
    primary = offer.get("primary") or {}
    # 最安が Amazon でないとき (ボタンの行き先もその店) は、店と値段を目盛りの中で言う
    gauge["cheapest"] = primary if primary.get("kind") == "cheapest" and primary.get("site") != "amazon" else None
    gauge["shops"] = [{"rakuten": "楽天", "yahoo": "Yahoo!"}[o["site"]] for o in offer.get("others") or []
                      if o["site"] in ("rakuten", "yahoo")]
    return gauge


def _enforce_amazon_image(
    data: dict[str, Any],
    raw_index: dict[str, dict[str, Any]],
    per_asin_root: pathlib.Path,
) -> bool:
    """#2812: 検証済み amazon.json の画像で ``product.image`` を強制上書きする。

    Jules (AI) はプロンプトの自律補完指示に基づき、より高解像度な画像 URL
    (``_AC_SX679_.jpg`` 等) を Web 検索から再構築して ``product.image`` を
    上書きすることがある。その際 ``+`` を含む画像 ID のパースを誤り、実在しない
    壊れた URL (404) を生成する事故が確認された (例 B0G5DLSTS8)。

    対策: 唯一の真実源である ``data/raw/per_asin/<ASIN>/amazon.json`` の
    ``image`` (無ければ ``images[0]``) で ``product.image`` を常に上書きする。
    同時に Jules 由来の ``product.images`` ギャラリーも amazon.json の検証済み
    配列で置き換え、ハルシネーション URL を本番から排除する。

    amazon.json に画像が無い ASIN は Jules 由来値を温存する (上書きしない)。
    上書きが発生したら True を返す (manifest 統計用)。

    #3314: 併せて ``product.image_width`` / ``image_height`` も authoritative
    image と同じ src から通す (fetch_amazon.py が per_asin snapshot に書く
    実寸。無ければキー自体を付けない fail-soft — Amazon の ``_SL500_`` は
    長辺500px指定で正方形とは限らないため、実寸が無い状態で固定値を出すと
    CLS を悪化させる)。
    """
    product = data.get("product") if isinstance(data.get("product"), dict) else None
    if not product:
        return False
    asin = product.get("asin")
    if not asin:
        return False

    authoritative_image = ""
    authoritative_gallery: list[str] = []
    authoritative_width: int | None = None
    authoritative_height: int | None = None
    for src in (raw_index.get(asin), _load_per_asin_amazon(per_asin_root, asin)):
        if not isinstance(src, dict):
            continue
        img = src.get("image")
        gallery = [u for u in (src.get("images") or []) if isinstance(u, str) and u]
        if not authoritative_image and isinstance(img, str) and img:
            authoritative_image = img
        if not authoritative_image and gallery:
            authoritative_image = gallery[0]
        if not authoritative_gallery and gallery:
            authoritative_gallery = gallery
        if (
            authoritative_width is None
            and isinstance(img, str)
            and img
            and img == authoritative_image
        ):
            w, h = src.get("image_width"), src.get("image_height")
            if isinstance(w, int) and isinstance(h, int) and w > 0 and h > 0:
                authoritative_width, authoritative_height = w, h

    if not authoritative_image:
        return False

    overwritten = product.get("image") != authoritative_image
    product["image"] = authoritative_image
    if authoritative_width and authoritative_height:
        product["image_width"] = authoritative_width
        product["image_height"] = authoritative_height
    else:
        product.pop("image_width", None)
        product.pop("image_height", None)
    # ギャラリーも検証済み配列で置換 (主画像が先頭)。amazon.json に複数枚あれば
    # ハルシネーション混入の可能性がある Jules 由来 images を捨てる。
    if authoritative_gallery:
        ordered = [authoritative_image] + [
            u for u in authoritative_gallery if u != authoritative_image
        ]
        product["images"] = ordered
    return overwritten


def _backfill_product_images(
    data: dict[str, Any],
    raw_index: dict[str, dict[str, Any]],
    per_asin_root: pathlib.Path,
) -> None:
    """Attach ``product.images`` (variant gallery) from raw/amazon.json
    or the per-ASIN snapshot. Jules-authored JSON only carries a single
    ``product.image``; PA-API ``images.variants.large`` gives us extra
    angles which the template renders as a thumbnail strip.

    Existing ``product.images`` (e.g. a future Jules schema bump) wins.
    """
    product = data.get("product") if isinstance(data.get("product"), dict) else None
    if not product:
        return
    asin = product.get("asin")
    if not asin:
        return
    existing = product.get("images")
    if isinstance(existing, list) and existing:
        return

    images: list[str] = []
    primary = product.get("image")
    if isinstance(primary, str) and primary:
        images.append(primary)
    for src in (raw_index.get(asin), _load_per_asin_amazon(per_asin_root, asin)):
        if not isinstance(src, dict):
            continue
        for u in src.get("images") or []:
            if isinstance(u, str) and u and u not in images:
                images.append(u)
        if len(images) > 1:
            break
    if len(images) > 1:
        product["images"] = images


def _fill_jsonld(data: dict[str, Any]) -> None:
    # 既存の jsonld を取得、なければ初期化
    jsonld = data.setdefault("jsonld", {})
    if not isinstance(jsonld, dict):
        data["jsonld"] = {}
        jsonld = data["jsonld"]

    product_data = data.get("product") or {}
    
    # 1. Product スキーマの動的生成
    if "product" not in jsonld or not isinstance(jsonld["product"], dict):
        jsonld["product"] = {
            "@context": "https://schema.org/",
            "@type": "Product",
            "name": product_data.get("name", data.get("title", "")),
            "image": product_data.get("image", ""),
            "description": data.get("meta_description", ""),
        }
        
    product_ld = jsonld["product"]
    
    # brand の補正
    raw_brand = product_data.get("brand")
    if _is_real_brand(raw_brand) and "brand" not in product_ld:
        product_ld["brand"] = {
            "@type": "Brand",
            "name": raw_brand
        }

    # 1. 評価 (AggregateRating) はここでは入れない。ページの点が決まった後に _frontmatter_meta が
    # _set_aggregate_rating で入れる。記事 JSON に書かれた値は使わない (navi-brain#292)
    product_ld.pop("aggregateRating", None)

    # 2. 価格帯 (AggregateOffer) の更新
    prices = product_data.get("prices")
    valid_prices = []
    if isinstance(prices, dict):
        for key in ("amazon", "rakuten", "yahoo"):
            entry = prices.get(key)
            if isinstance(entry, dict):
                try:
                    p = int(entry.get("price") or 0)
                    if p > 0 and not entry.get("is_search", False):
                        valid_prices.append(p)
                except (TypeError, ValueError):
                    pass
    
    if valid_prices:
        low_price = min(valid_prices)
        high_price = max(valid_prices)
        offer_count = len(valid_prices)
    else:
        best_price = product_data.get("best_price")
        try:
            bp = int(best_price or 0)
        except (TypeError, ValueError):
            bp = 0
        if bp > 0:
            low_price = bp
            high_price = bp
            offer_count = 1
        else:
            low_price = 0
            high_price = 0
            offer_count = 0

    if offer_count > 0:
        offers = product_ld.setdefault("offers", {})
        offers.update({
            "@type": "AggregateOffer",
            "lowPrice": str(low_price),
            "highPrice": str(high_price),
            "priceCurrency": "JPY",
            "offerCount": str(offer_count),
        })
    else:
        # #4826 項目6: 有効価格ゼロのときは offers を **消す**。
        #
        # 従来はこの分岐が無く、offer_count == 0 の記事では offers を更新しないまま
        # 抜けていた。記事 JSON が `jsonld.product.offers` を持っていれば、表示は
        # 「取り扱い確認」なのに構造化データだけが古い価格を主張する、という形に
        # なりうる。#5130 で潰した「買えないものを買えるかのように出さない」と
        # 同じクラスで、しかも構造化データ側は読者に見えないぶん気付けない。
        #
        # 2026-08-18 実測ではこの経路は発火しない。build 時点で有効価格ゼロに
        # なる記事は 67 件あるが、**2,085 記事のいずれも `jsonld.product.offers`
        # を持っていない** (offers を作るのはこの関数だけ)。つまり今は到達不能で、
        # 生成側が offers を書き始めた瞬間に初めて成立する穴だった。
        # 「偶然そうなっている」に頼らないためのガードとして置く。
        product_ld.pop("offers", None)

    # 2. FAQ スキーマの動的生成
    faq = data["faq_merged"] if "faq_merged" in data else (data.get("faq_extended") or data.get("faq") or [])
    if faq:
        if "faq" not in jsonld or not isinstance(jsonld["faq"], dict):
            jsonld["faq"] = {
                "@context": "https://schema.org/",
                "@type": "FAQPage",
                "mainEntity": []
            }
        
        if isinstance(jsonld.get("faq"), dict):
            jsonld["faq"]["mainEntity"] = [
                {
                    "@type": "Question",
                    "name": q.get("question", ""),
                    "acceptedAnswer": {"@type": "Answer", "text": q.get("answer", "")},
                }
                for q in faq
            ]

    # 3. Breadcrumb スキーマの動的生成
    breadcrumbs = data.get("breadcrumbs") or []
    if breadcrumbs:
        if "breadcrumb" not in jsonld or not isinstance(jsonld["breadcrumb"], dict):
            jsonld["breadcrumb"] = {
                "@context": "https://schema.org/",
                "@type": "BreadcrumbList",
                "itemListElement": []
            }
        
        if isinstance(jsonld.get("breadcrumb"), dict):
            jsonld["breadcrumb"]["itemListElement"] = [
                {
                    "@type": "ListItem",
                    "position": i + 1,
                    "name": b.get("name", ""),
                    "item": b.get("url", ""),
                }
                for i, b in enumerate(breadcrumbs)
            ]




def _load_git_history(src_path: pathlib.Path) -> dict[str, dict[str, Any]]:
    """git log を一括実行し、各記事 JSON ファイルの更新履歴を取得する。
    返り値の形式: { "2026-05-11-B00I7JXEEA.json": { "lastmod": "ISO_DATE", "update_count": N } }
    """
    import subprocess
    history: dict[str, dict[str, Any]] = {}
    src_dir_str = str(src_path).replace("\\", "/")
    if not src_dir_str.endswith("/"):
        src_dir_str += "/"

    try:
        # git log を実行してコミット時のファイル変更リストを取得
        res = subprocess.run(
            ["git", "log", "--name-only", "--pretty=format:COMMIT:%cI"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True
        )
        lines = res.stdout.splitlines()
    except Exception as e:
        print(f"  ! Failed to retrieve git log: {e}. Fallback to file timestamps.")
        return {}

    current_commit_date = None
    for line in lines:
        line = line.strip()
        if not line:
            continue
        if line.startswith("COMMIT:"):
            current_commit_date = line[7:]
        else:
            normalized_line = line.replace("\\", "/")
            if normalized_line.startswith(src_dir_str) and normalized_line.endswith(".json"):
                basename = normalized_line[len(src_dir_str):]
                if basename.endswith(SUFFIX_SKIP):
                    continue
                if basename not in history:
                    history[basename] = {
                        "lastmod": current_commit_date,
                        "update_count": 0
                    }
                history[basename]["update_count"] += 1
    return history


def _clamp_lastmod_to_date(lastmod: str, date_str: str) -> str:
    """#2814: lastmod が公開日 (date) より過去なら date に同期して返す。

    Jules は未来日ハルシネーション防止のため date を JST 当日 10 時に予約公開風
    で設定するが、PR の auto-merge は UTC で走るため git commit 時刻 (=lastmod)
    が date より数時間〜前日に巻き戻る。すると JSON-LD で dateModified <
    datePublished、sitemap lastmod の逆転、post_meta の「最終更新: 前日」誤表示
    を招く。実時点として lastmod < date のとき lastmod を date に丸める。

    aware/naive の混在等でパースに失敗した場合は日付文字列 (YYYY-MM-DD) 比較に
    fallback する (テンプレ post_meta.html が実際に比較するのも日付部分のため)。
    どちらも判定不能なら lastmod を素通しする。
    """
    if not lastmod or not date_str:
        return lastmod
    try:
        lm = datetime.fromisoformat(lastmod.replace("Z", "+00:00"))
        dt = datetime.fromisoformat(date_str.replace("Z", "+00:00"))
        if (lm.tzinfo is None) != (dt.tzinfo is None):
            raise TypeError("naive/aware mismatch")
        return date_str if lm < dt else lastmod
    except (ValueError, TypeError):
        # 日付部分 (先頭 10 文字 YYYY-MM-DD) のみで比較
        if lastmod[:10] and date_str[:10] and lastmod[:10] < date_str[:10]:
            return date_str
        return lastmod


def _resolve_page_asin(product: dict[str, Any] | None, slug: str) -> str:
    """product.asin があればそれを使い、無ければ slug 末尾の ASIN パターンから復元する。
    front matter の url (``/products/<asin>/``) 生成と #1980 query_intent 照合キーの
    両方で同じ解決ロジックを使うための共有ヘルパー。
    """
    asin = (product or {}).get("asin")
    if asin:
        return asin
    m = re.search(r"-(B0[A-Z0-9]{8})$", slug, flags=re.IGNORECASE)
    return m.group(1) if m else slug


def _frontmatter_meta(
    data: dict[str, Any],
    slug: str,
    draft: bool,
    git_history: dict[str, dict[str, Any]],
    json_file_path: pathlib.Path,
    score_result: ScoreResult | None = None,
    query_intent_map: dict[str, str] | None = None,
    canonical_overrides: dict[str, str] | None = None,
    stock_title_override: str | None = None,
    asin_redirect_map: dict[str, list[str]] | None = None,
    extra_aliases: list[str] | None = None,
    rewrite_ident: rewrite_identity.Identity | None = None,
    has_official_howto: bool | None = None,
    no_search_asins: set[str] | None = None,
) -> dict[str, Any]:
    # #2686 / #4964: 「どこで買える/在庫」型が適用された記事は決定的生成の
    # タイトルを最優先で使う (元 JSON の title / title_variants は書き換えず、
    # build 時にだけ差し替える)。ロールアウト日以降 かつ 在庫状態が確定した
    # 記事だけがここに入るので、既存記事の title は一切影響を受けない。
    if stock_title_override:
        title = stock_title_override
    else:
        title = data.get("title", "No Title")
        variants = data.get("title_variants") or []
        if variants and isinstance(variants[0], dict) and variants[0].get("title"):
            title = variants[0]["title"]
    # #4828 howto_title_promise: 公式の取説・あそびかたが無いページの h1・一覧では
    # 「遊び方」を約束しない。<title> (seo_title) の判定は元の題で行い、変えない。
    stored_title = title
    if has_official_howto is False:
        title = official_howto.strip_howto_promise(title)
    description = data.get("meta_description_optimized") or data.get("meta_description", "")

    product = data.get("product") or {}
    asin = _resolve_page_asin(product, slug)

    # git_history から値を取得する
    json_filename = json_file_path.name
    history_entry = git_history.get(json_filename)
    
    if history_entry:
        lastmod = history_entry["lastmod"]
        update_count = history_entry["update_count"]
    else:
        # 暫定化: コミットがない場合（新規ファイル等）や Git が無効な場合はファイルの最終更新日時を使用
        try:
            mtime = json_file_path.stat().st_mtime
            lastmod = datetime.fromtimestamp(mtime).astimezone().isoformat()
        except Exception:
            lastmod = data.get("date", datetime.now().isoformat())
        update_count = 1

    # #2814: 公開日より過去の lastmod を date に同期 (UTC commit 時差の逆転是正)
    article_date = data.get("date", datetime.now().isoformat())
    lastmod = _clamp_lastmod_to_date(lastmod, article_date)

    meta: dict[str, Any] = {
        "title": title,
        "date": article_date,
        "lastmod": lastmod,
        "update_count": update_count,
        # #2817 Phase 2: JP タグ文字列を英語スラッグへ変換して書き込む。表示名 (JP) は
        # content/tags/<slug>/_index.md の title front matter が担う (Hugo .Title/.LinkTitle)。
        "tags": [_term_to_slug(t.rstrip(". ")) for t in data.get("tags", []) if t],
        "slug": slug,
        "url": f"/products/{asin.lower()}/",
        # navi-brain#164 R1: 外したページ (data/asin_redirects.json) の旧 URL をここへ転送する
        # #165 T16: extra_aliases は書き直しで消えた旧 slug の /posts/<old_slug>/ (重複は呼び出し側で除く)
        "aliases": [f"/posts/{slug.lower()}/"] + asin_redirects.aliases_for(asin, asin_redirect_map or {})
        + [a for a in (extra_aliases or []) if a != f"/posts/{slug.lower()}/"],
        "draft": draft,
        "description": description,
        "keywords": data.get("keywords", []),
    }
    age_months = build_category_hubs.age_min_months_from_article(data)
    if age_months is not None:
        age_hub = next((key for key, bucket in build_category_hubs.AGE_HUBS.items()
                        if bucket["min_months"] <= age_months < bucket["max_months"]), None)
        if age_hub:
            meta["age_hub"] = age_hub
    # #5083 項目2: SERP に出る <title> だけを詰める。`title` は <h1> と一覧の
    # アンカーにも使われる読者向けの文字列なので触らない。組み上がりが現行より
    # **短くなるページにだけ** front matter を出す (根拠は scripts/seo_title.py)。
    seo_article = data
    if rewrite_ident is not None and (
        rewrite_ident.has_review_signals is not None or rewrite_ident.has_target_age is not None
    ):
        # 台帳に保存した判定を <title> の構成にだけ反映し、記事 JSON は変更しない。
        seo_article = dict(data)
        if rewrite_ident.has_review_signals is not None:
            seo_article["review_signals"] = [True] if rewrite_ident.has_review_signals else []
        if rewrite_ident.has_target_age is not None:
            seo_product = dict(data.get("product") or {})
            seo_product["target_age"] = "記録済み" if rewrite_ident.has_target_age else ""
            seo_article["product"] = seo_product
    seo_title_value = seo_title.build_seo_title(
        seo_article, stored_title, where_to_buy=bool(stock_title_override)
    )
    # navi-brain#278: 紙の絵本は <title> も書き手の題のまま (口コミ・最安値の型にしない)
    if seo_title_value and not toy_type.is_trial_book((data.get("product") or {}).get("asin")):
        meta["seo_title"] = seo_title_value
    # navi-brain#301: 検索結果に出る説明文だけを、店の答えに替える (一覧や SNS の説明文は書き手のまま)
    answer_desc = store_answer.description(product.get("name") or "", data.get("store_answer"), description)
    if answer_desc:
        meta["seo_description"] = answer_desc
    # #1980: A-7 (GSC query intent 分類, data/analytics/query_intent.json) がこの
    # ページの主要検索意図を確定させている場合のみ CTA レイアウトを切替。未検出
    # ページ・ファイル不在時は front matter に一切書かない = 現行レイアウト不変。
    if query_intent_map:
        cta_intent = query_intent_map.get(meta["url"])
        if cta_intent:
            meta["cta_layout"] = cta_intent
    # #2370: A-3 query cannibalization 統合。編集判断で「弱い方の記事を主役
    # URL へ集約する」と決めたページのみ canonicalURL を付与し、head.html の
    # <link rel="canonical"> をそちらに向ける (post_canonical.html の可視
    # "originally published at" リンクは ShowCanonicalLink 未設定のため出ない)。
    if canonical_overrides:
        canonical_target = canonical_overrides.get(meta["url"])
        if canonical_target:
            meta["canonicalURL"] = canonical_target
    # navi-brain#301: 検索にも読者にも長く出ていないページ (scripts/no_search_pages.py の一覧)。
    # head.html が noindex, follow を出し、sitemap.xml が外す。ページ自体は今までどおり
    # (別の URL を正本にしているページは、正本の指定だけにする)
    if no_search_asins and asin.upper() in no_search_asins and "canonicalURL" not in meta:
        meta["noSearch"] = True
    image_url = product.get("image") or ""
    if image_url:
        meta["product_image"] = image_url
        # Issue #1300 ②: og:image / twitter:image を商品画像で上書き。
        # PaperMod の opengraph.html / twitter_cards.html は .Params.images が
        # 設定されていれば _funcs/get-page-images 経由で最初の URL を採用する
        # (未設定だと site.Params.images の /og-image.jpg 汎用画像に fallback)。
        #
        # Issue #1494: Amazon CDN の元画像が 500x455 程度しかない商品が多く、
        # og:image:width=1200 を宣言しても X (summary_large_image) / Threads /
        # FB で preview が劣化または抑止される。build 時に専用 1200x630 画像を
        # 合成して /og/<asin>.jpg に出力 → og:image をそちらに差し替える。
        # 失敗時は従来挙動 (Amazon 画像 URL を直接 og:image) に fallback。
        og_image_path = None
        try:
            from build_og_image import build_og_image  # type: ignore

            out = build_og_image(
                asin=asin,
                image_url=image_url,
                title=title,
                out_dir=pathlib.Path("hugo/static/og"),
            )
            if out:
                og_image_path = f"/og/{asin.lower()}.jpg"
        except Exception as e:
            print(f"build_og_image failed for {asin}: {e}")
        # Issue #1500: PR #1302 (#1300) で og:image を per-page 化した際、`meta["images"]`
        # を 1 枚に固定したため、PaperMod の opengraph.html 既存仕様 (`.Params.images`
        # の最大 6 枚を og:image として range emit) が活かされていなかった。
        # _backfill_product_images() で build 時に組み立てた product["images"]
        # (primary + PA-API variants 最大 6 枚) を残りの og:image 候補として併出する。
        #
        # platform 仕様: X (twitter:image) / Threads は単一画像しか採用しないが、
        # Facebook は share dialog で選択肢化、LinkedIn は最初の 1 枚を採用。
        # link preview UI の carousel 化は organic post の standard 仕様には無いが、
        # 「実装側で 1 枚に絞る」boundary は外し、platform の挙動は live 観測する。
        # 先頭は build-time 合成 OG (1200x630 brand band 化) を維持して X の
        # summary_large_image の主画像はそのまま。
        images_list: list[str] = []
        if og_image_path:
            images_list.append(og_image_path)
        for u in (product.get("images") or [])[:6]:
            if isinstance(u, str) and u and u not in images_list:
                images_list.append(u)
        if not images_list and image_url:
            images_list.append(image_url)
        meta["images"] = images_list[:6]   # PaperMod opengraph.html の `first 6` と一致
    # 2026-05-15 (@J Phase 1): data/brand_taxonomy.yaml に基づくブランド正規化。
    # raw brand (Jules / API 取得時の表記ゆれ含む) → canonical 名に統一して
    # Hugo /brands/<canonical>/ ページで集約検索できるようにする。
    # 旧 UI 側ブラックリストはこちらに移譲済。
    raw_brand = product.get("brand")
    if raw_brand:
        nb = normalize_brand(raw_brand)
        # navi-brain#165 T1: 辞書に無いブランドは元の名前を表示名にする
        # (ブランド名でない語は「ノーブランド」のまま)。tier・ハブ・タクソノミーの
        # 扱いは nb のまま (下の brands は exclude_from_taxonomy で入らない)。
        meta["brand"] = brand_display_name(raw_brand, nb)
        meta["brand_raw"] = raw_brand
        meta["brand_tier"] = nb.tier
        meta["brand_region"] = nb.region
        meta["brand_match_type"] = nb.match_type
        # #2817 Phase 2: brands タクソノミー (Hugo /brands/<slug>/ の URL) だけ英語
        # スラッグ化する。meta["brand"] (単数, 構造化データ/表示用) は JP canonical
        # のまま維持する。
        if not nb.exclude_from_taxonomy:
            meta["brands"] = [_term_to_slug(nb.canonical)]
    if product.get("name"):
        meta["product_name"] = product["name"]
    if product.get("age_range"):
        meta["age_range"] = product["age_range"]
    
    # 年齢フィルター用の最小月数メタデータを追加。読み方は _resolve_age_min_months
    # (関連のおすすめを選ぶ索引 _build_article_index と共用。navi-brain#165 T2)。
    # 不明なら age_min_months を書かない。0 を書くと「0ヶ月から遊べる」と
    # 区別できず、年齢で絞る機能 (診断・年齢フィルタ) に乳児向けとして混ざる (#9186)。
    age_min_months = _resolve_age_min_months(data)
    if age_min_months is not None:
        meta["age_min_months"] = age_min_months
    # navi-brain#165 T2: 📚 関連 (related_carousel.html) が種類で候補を絞るための種類。
    # 🌱 半年〜1年後は build 側で選んだカードの一覧を渡し、Hugo は表示だけにする。
    if data.get("toy_types"):
        meta["toy_types"] = list(data["toy_types"])
    if data.get("future_age_cards"):
        meta["future_age"] = list(data["future_age_cards"])
    # navi-brain#216: ゲームの記事は「家族で遊べるゲーム」(/family-games/) の同じ年齢帯へ
    # 送る (related_carousel.html のバナー)。判定は family_games_page.py と同じ。
    games_band = family_games_page.band_for_article(data)
    if games_band:
        meta["family_games_band"] = games_band
    # navi-brain#218 T1: 室内遊具の記事は /indoor-play/ の同じ種類の節へ送る (判定はページの選び方と同じ)
    indoor_kind = indoor_play_page.kind_of(data)
    if indoor_kind:
        meta["indoor_play"] = indoor_kind.key
    # navi-brain#218: 磁石ブロックの記事は /magnet-blocks/ の同じ形の節へ送る
    magnet_kind = magnet_blocks_page.kind_of(data)
    if magnet_kind:
        meta["magnet_blocks"] = magnet_kind.key

    # #1124: Jules 側の ivs_score / ivs_detail 生成は廃止。スコアは
    # score_calculator で算出する一本化された source-of-truth に揃える (navi-brain#293 案3)。
    is_book = toy_type.is_trial_book(asin)
    no_score = no_score_items.is_no_score(asin)
    sr = None if no_score else _page_score(data, score_result)
    if not no_score and (marks := safety_words.mark_names(data)):
        meta["safety_marks"] = marks
    if is_book:
        # navi-brain#291: 紙の絵本は点の代わりに「楽しみ方」をカードに出す
        meta["picture_book"] = True
        fun = (picture_book_guide.view(asin) or {}).get("fun") or []
        if fun:
            meta["book_fun"] = f'{fun[0]["icon"]} {fun[0]["label"]}'
        reason = card_reason(data)
        if reason is not None:
            meta["card_reason"] = reason
    elif no_score:
        meta["no_score"] = True
        reason = card_reason(data)
        if reason is not None:
            meta["card_reason"] = reason
    elif sr is not None:
        meta["ivs_score"] = sr.ivs_score
        meta["ivs_score_100"] = sr.total_100
        reason = card_reason(data, sr.total_100)
        if reason is not None:
            meta["card_reason"] = reason
        meta["score_breakdown"] = sr.breakdown
        # 4 軸 (#589) — カード一覧で簡易バーを描くために frontmatter に持たせる。
        # index.json / Hugo partial がここを読む。スケール定義は score_calculator 一元管理。
        meta["ivs_axes"] = compute_ivs_axes(sr.breakdown)
    # Issue #1297: Hugo の .Params map はキーを小文字化するため、JSON-LD を
    # ネスト dict のまま渡すと aggregateRating → aggregaterating のように
    # schema.org キーが壊れる。各値を JSON 文字列としてシリアライズし、
    # template 側は | safeJS で素通しする。
    # `<` / `>` / `&` は HTML escape して </script> 衝突を防ぐ
    # (Go encoding/json のデフォルト挙動と同等)。
    meta_jsonld: dict[str, Any] = {}
    product_ld = _set_aggregate_rating(data, sr)
    if data.get("jsonld"):
        for k, v in data["jsonld"].items():
            if isinstance(v, (dict, list)):
                s = json.dumps(v, ensure_ascii=False)
                s = s.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
                meta_jsonld[k] = s
            else:
                meta_jsonld[k] = v
    # Issue #1301 B4 Stage 2: WebPage JSON-LD (author / reviewedBy / creator)。
    # AI 下書きと人間レビューを分離可視化する。既存 product/faq/breadcrumb と並列 emit。
    if product and asin:
        webpage_ld = _build_webpage_jsonld(
            product=product,
            tags=meta.get("tags") or [],
            title=title,
            date=str(data.get("date") or lastmod),
            lastmod=lastmod,
            asin=str(asin),
        )
        s = json.dumps(webpage_ld, ensure_ascii=False)
        s = s.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
        meta_jsonld["webpage"] = s

        # Issue #1301 B5: 個別 Review JSON-LD。Product.aggregateRating とは別に
        # おもちゃロボの独自レビュー 1 件を Review として emit。
        # 点を付けない品には出さない (reviewRating が要るため。navi-brain#291)
        review_body = _extract_review_body(data) if sr is not None else ""
        if review_body:
            # Product に入れた aggregateRating/offers を itemReviewed の Product にも再掲して
            # GSC「offers/review/aggregateRating が必要」エラーを防ぐ。
            review_ld = _build_review_jsonld(
                product=product,
                title=title,
                date=str(data.get("date") or lastmod),
                ivs_score=sr.ivs_score,
                review_body=review_body,
                asin=str(asin),
                aggregate_rating=product_ld.get("aggregateRating"),
                offers=product_ld.get("offers"),
            )
            if review_ld:
                s = json.dumps(review_ld, ensure_ascii=False)
                s = s.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
                meta_jsonld["review"] = s

        # Issue #1301 B6: HowTo JSON-LD (「選び方」確認ステップ)。
        # narrative の why_this_product / daily_use / safety_note / gift_appeal を
        # 4-5 ステップに programmatic に組み立てる。
        # 「何が伸びるか」「安全性」を確かめるおもちゃ用の手順なので、点を付けない品には出さない
        howto_ld = None if no_score else _build_howto_jsonld(product=product, data=data, asin=str(asin))
        if howto_ld:
            s = json.dumps(howto_ld, ensure_ascii=False)
            s = s.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
            meta_jsonld["howto"] = s

    if meta_jsonld:
        meta["jsonld"] = meta_jsonld
    if data.get("breadcrumbs"):
        meta["breadcrumbs"] = data["breadcrumbs"]
    # #3568 E5: 価格情報取得日 (_attach_price_freshness が設定済みの場合のみ)
    if data.get("price_checked_at"):
        meta["price_checked_at"] = data["price_checked_at"]

    # 2026-05-21 (#516): 価格ソート用のメタデータ追加
    if product and isinstance(product.get("prices"), dict):
        prices = product["prices"]
        for key in ("amazon", "rakuten", "yahoo"):
            entry = prices.get(key)
            if isinstance(entry, dict):
                try:
                    price_val = int(entry.get("price") or 0)
                    if price_val > 0:
                        meta[f"price_{key}"] = price_val
                        # その価格を取った日 (index.json で AI などに渡す)。
                        # Amazon の分は上の price_checked_at と同じ値
                        checked = _price_checked_on(key, entry)
                        if checked:
                            meta[f"price_{key}_checked_at"] = checked
                except (TypeError, ValueError):
                    pass

    return meta


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--src", default="data/articles/")
    parser.add_argument("--dst", default="hugo/content/posts/")
    parser.add_argument("--min-score", type=int, default=0,
                        help="If >0, set draft=true when quality total_score < value (requires --gate)")
    parser.add_argument("--gate", action="store_true",
                        help="Run quality_gate after each render (scores the article in-place; "
                             "no sidecar is written)")
    parser.add_argument("--schema", default="data/schema/article.schema.json",
                        help="Schema path used when --gate is set")
    parser.add_argument("--raw-amazon", default="data/raw/amazon.json",
                        help="Raw amazon.json used to back-fill badge fields (availability/loyalty_points/savings_percentage)")
    parser.add_argument("--per-asin-root", default="data/raw/per_asin",
                        help="Directory holding per-ASIN amazon snapshots used as a back-fill fallback when raw/amazon.json no longer contains the ASIN")
    parser.add_argument("--hugo-config", default="hugo/config.toml",
                        help="Hugo config used to derive site base path for internal links on competitor cards")
    parser.add_argument("--query-intent", default="data/analytics/query_intent.json",
                        help="A-7 query intent classification (#1980); used to set cta_layout front matter")
    parser.add_argument("--canonical-overrides", default="data/analytics/canonical_overrides.json",
                        help="A-3 query cannibalization canonical consolidation (#2370); used to set canonicalURL front matter")
    parser.add_argument("--no-search-pages", default="data/no_search_pages.json",
                        help="navi-brain#301: ASINs with no search impressions and no readers; used to set noSearch front matter")
    parser.add_argument("--asin-redirects", default=str(asin_redirects.DEFAULT_PATH),
                        help="navi-brain#164: retired ASIN -> replacement ASIN; adds the old /products/ URL "
                             "to the replacement page's aliases")
    parser.add_argument("--rewrite-identity", default=rewrite_identity.LEDGER_PATH,
                        help="#165 T16: 書き直し前の題・商品名・date の台帳。行がある ASIN だけ、表示を元の値にする")
    parser.add_argument("--rewrite-ledger", default=rewrite_queue.LEDGER_PATH,
                        help="#165 T16: 書き直しの完了台帳。過去の old_slug の /posts/<old_slug>/ を aliases に足す")
    parser.add_argument("--format-log", default=None,
                        help="#7954: path to append the per-page article-format transition log "
                             "(e.g. data/analytics/history/article_format.jsonl). Unset by default "
                             "so local/test builds never mutate committed history.")
    parser.add_argument("--page-scores-out", default=None,
                        help="記事ページに出した知育スコアの書き出し先 (page_scores.py)。既定では "
                             "--src / --dst が本番 (data/articles → hugo/content/posts) のときだけ "
                             "hugo/data/page_scores.json に書く (試しのビルドが本物を書き換えないように)")
    args = parser.parse_args()
    # navi-brain#293: 作り手の台帳が崩れていたら、ここで止める。記事ごとの計算まで進むと例外が
    # 1 本ずつ握りつぶされ、古い点のままのページや抜けたページが黙って公開される
    maker_evidence.load()
    page_scores_out: pathlib.Path | None = (
        pathlib.Path(args.page_scores_out) if args.page_scores_out
        else (page_scores.DEFAULT_PATH if page_scores.is_production_build(args.src, args.dst) else None)
    )
    rendered_scores: dict[str, dict[str, Any]] = {}
    # 一覧のカードに出す値段の図。商品ページのグラフと同じものを、同じ時に書き出す
    card_charts: dict[str, dict[str, Any]] = {}

    # #5087: 他の処理より先に解決し、失敗するなら早期に落とす。テンプレへは
    # data["amazon_partner_tag"] として注入する (post.md.j2 の affiliate_url
    # マクロと competitor-card の既定が参照する)。
    amazon_partner_tag = _resolve_amazon_partner_tag(pathlib.Path(args.hugo_config))
    # secret は旧 ID のまま残りうるので見ない。置き換え先は commit 済みの SSOT だけ。
    vc_sid = _load_committed_affiliate_param("valuecommerceSid", pathlib.Path(args.hugo_config))
    vc_pid = _load_committed_affiliate_param("valuecommercePid", pathlib.Path(args.hugo_config))
    # omcha-ops#19 P2: らくらくベビー導線の URL。未設定なら既定の公式 URL に
    # 落ちるだけなので、tag と違って不在で落とす必要はない。
    baby_registry_url = _load_baby_registry_url(pathlib.Path(args.hugo_config))
    baby_registry_offer = _baby_registry_offer()

    evaluate_article = None
    schema: dict[str, Any] = {}
    if args.gate:
        try:
            from quality_gate import evaluate_article  # type: ignore
        except ImportError as e:
            print(f"--gate requested but quality_gate import failed: {e}")
            return
        schema_path = pathlib.Path(args.schema)
        if schema_path.exists():
            try:
                schema = json.loads(schema_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as e:
                print(f"--gate: schema parse error ({schema_path}): {e}")
                schema = {}

    src_path = pathlib.Path(args.src)
    dst_path = pathlib.Path(args.dst)
    dst_path.mkdir(parents=True, exist_ok=True)
    raw_amazon_index = _load_raw_amazon_index(pathlib.Path(args.raw_amazon))
    per_asin_root = pathlib.Path(args.per_asin_root)
    raw_root = pathlib.Path(args.raw_amazon).parent
    # #2953 C案: fetch_amazon.write_per_asin_snapshot が out_root.parent/price_history
    # に append する自前価格履歴。out_root は raw_root (通常 data/raw) と同じ基準。
    price_history_root = raw_root.parent / "price_history"
    # 日次レーン (price_watch)。週次レーン (price_history) とは書き込み元が別
    # リポジトリ (single-writer) だが、読む側は両方をマージする。2 レーンは
    # dedupe が独立に効いて位相がずれるため実測でほぼ相補で、片方を捨てると
    # 観測点を落とす。詳細は where_to_buy_format.build_price_history_note。
    price_watch_history_root = raw_root.parent / "price_watch" / "history"
    # #5120 追補: 日次レーンの「最新1件」スナップショット。「毎日巡回」表記の
    # 根拠 (checked_daily / last_checked_date) はここから読む。
    price_watch_latest_path = price_watch_history_root.parent / "latest.json"
    # 品切れのページの「在庫のある近い商品」の候補 (今 Amazon で買えるものだけ)
    watch_buyable, watch_states = _load_watch_stock(price_watch_latest_path)
    semantic_neighbors = _load_semantic_neighbors(pathlib.Path("hugo/data/semantic_related.json"))
    rakuten_matched_index = _load_matched_index(raw_root / "rakuten_matched.json")
    yahoo_matched_index = _load_matched_index(raw_root / "yahoo_matched.json")
    # トイザらスの楽天店・Yahoo 店の出品 (fetch_store_offers.py)。在庫表に店名の行として出す
    store_offers_index = _load_store_offers(raw_root / "store_offers.json")
    # #12305: 確認日が古い楽天・Yahoo の価格を隠す境目 (確かめ直しが一巡するまでは None)
    shop_stale_cutoff = market_prices.stale_cutoff(raw_root)
    print(f"market_prices: shop stale cutoff = {shop_stale_cutoff.isoformat() if shop_stale_cutoff else 'off'}")
    # #4007: 「現在の Amazon 価格」の日次観測 index。latest.json を 1 回読んで
    # 全記事と関連のおすすめの索引で使い回す (無い/古い場合は per_asin 週次レーンへ自動フォールバック)。
    price_watch_index = price_overlay.load_watch_index(include_out_of_stock=True)
    print(f"price_overlay: price_watch index = {len(price_watch_index)} ASIN")

    def prepare_prices(d: dict[str, Any]) -> tuple[Any, bool, bool]:
        return _apply_price_inputs(
            d, raw_amazon_index=raw_amazon_index, price_watch_index=price_watch_index,
            per_asin_root=per_asin_root, rakuten_matched_index=rakuten_matched_index,
            yahoo_matched_index=yahoo_matched_index, shop_stale_cutoff=shop_stale_cutoff,
            amazon_partner_tag=amazon_partner_tag,
        )

    article_index = _build_article_index(src_path, per_asin_root, price_watch_index,
                                         prepare_prices=prepare_prices)
    # navi-brain#293: レーダーの点線 (同じ種類のふつう) は、手で書かずに毎回全記事から出す
    usual_scores = decide_panel.usual_by_kind(a["score_parts"] for a in article_index.values() if a.get("score_parts"))
    site_base_path = _site_base_path(pathlib.Path(args.hugo_config))
    git_history = _load_git_history(src_path)
    query_intent_map = _load_query_intent_map(pathlib.Path(args.query_intent))
    if query_intent_map:
        print(f"cta_layout: loaded {len(query_intent_map)} page(s) with classified query intent")
    canonical_overrides = _load_canonical_overrides(pathlib.Path(args.canonical_overrides))
    if canonical_overrides:
        print(f"canonicalURL: loaded {len(canonical_overrides)} page(s) with A-3 canonical override")
    no_search_asins = no_search_pages.load(pathlib.Path(args.no_search_pages))
    if no_search_asins:
        print(f"noSearch: loaded {len(no_search_asins)} page(s) kept out of search")
    asin_redirect_map = asin_redirects.load(pathlib.Path(args.asin_redirects))
    if asin_redirect_map:
        print(f"aliases: {sum(map(len, asin_redirect_map.values()))} retired product URL(s) redirected")
    retired_asins = asin_redirects.retired_asins(asin_redirect_map)
    # #165 T16: 書き直しで題・見出し・在庫型・公開日・旧 URL の転送が変わるのを防ぐ。
    # 台帳に行が無い記事 (= 書き直しの印を付けていない記事) には何もしない。
    rewrite_old_slugs = rewrite_identity.load_old_slugs(args.rewrite_ledger)
    rewrite_identities = rewrite_identity.load(args.rewrite_identity, rewrite_old_slugs)
    if rewrite_identities:
        print(f"rewrite_identity (#165 T16): {len(rewrite_identities)} ASIN(s) keep their original title/name/date")
    rewrite_identity_applied = 0
    rewrite_alias_pages = 0

    # 年齢別発達段階目安データのロード
    stages_path = pathlib.Path("hugo/data/development_stages.json")
    stages_data = {}
    if stages_path.exists():
        try:
            stages_data = json.loads(stages_path.read_text(encoding="utf-8"))
        except Exception as e:
            print(f"Failed to load development_stages.json: {e}")

    template_file = pathlib.Path("scripts/templates/post.md.j2")
    if not template_file.exists():
        print("Template not found")
        return

    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(str(template_file.parent)),
        autoescape=False,
        keep_trailing_newline=True,
    )
    env.filters["amazon_stock_state"] = amazon_stock_state
    env.globals["source_link"] = source_link
    template = env.get_template(template_file.name)

    price_overlay_stats = {"price_watch": 0, "per_asin": 0, "none": 0, "body_stale": 0,
                           "unpriced_cleared": 0}
    amazon_spec_added = 0

    # #2686 / #4964: 「どこで買える/在庫」記事型。stock_index は price_watch の
    # latest.json を 1 回読んで全記事で使い回す (price_watch_index と別読み
    # だが同じ小さいファイルなのでコスト無視できる — stock_status.py 側の
    # 設計判断: avail 文言は price_overlay の価格 index に無いので別途読む)。
    stock_index = stock_status.load_stock_index()
    stock_title_applied = 0
    howto_faq_dropped = 0
    hidden_list = hidden_sentences.load()
    hidden_n = 0
    faq_merge_stats: dict[str, int] = {}
    # #7959 (#7955 C 改訂版): official_howto_block を出したページ数と、
    # そのうち reviewed steps 付きだった件数。
    official_howto_block_applied = 0
    official_howto_block_with_steps = 0

    rendered = 0
    skipped_legacy = 0
    discontinued_count = 0
    cta_layout_applied = 0
    # #3332 N3 消費側: internal_link_suggestions の注入/drop 件数を run 全体で合算。
    internal_links_injected_total = 0
    internal_links_dropped_total = 0
    # navi-brain#165 T1: closing の定型句を置き換えた記事 / 置き換え後も点数と食い違う記事
    score_claim_stats = {"closing_replaced": 0, "remaining": 0}
    # navi-brain#239: 発売日を過ぎた「発売予定」を直した数
    release_tense_stats = {"phrases": 0, "articles": 0}
    release_today = datetime.now(_JST_TZ).date()

    # 充足率統計データの初期化
    stats = {
        "youtube": {"primary": 0, "fallback": 0, "missing": 0},
        "news": {"primary": 0, "fallback": 0, "missing": 0},
        "books": {"primary": 0, "fallback": 0, "missing": 0},
        "omcha": {"primary": 0, "fallback": 0, "missing": 0},
    }
    # #677: per-ASIN fallback breakdown. ``manifest["by_asin"][asin]["fallbacks"]``
    # records which path each media source took (primary / fallback_used / missing)
    # for drill-down beyond the aggregate summary.
    by_asin: dict[str, dict[str, Any]] = {}

    # #7954: 記事型 (stock/legacy) + 公式手順の有無 + redated をページ単位で
    # 記録する追記型ログ。--format-log 指定時のみ準備する (通常ビルドへの
    # コストをゼロにするため)。
    format_log_path: pathlib.Path | None = None
    format_log_earliest_dates: dict[str, str] = {}
    format_log_asin_origin_pool: dict[str, str] = {}
    format_log_previous_states: dict[str, dict[str, Any]] = {}
    format_log_current_states: dict[str, dict[str, Any]] = {}
    format_log_target_date = ""
    format_log_snapshot = False
    if args.format_log:
        format_log_path = pathlib.Path(args.format_log)
        all_stems = [
            g.stem for g in src_path.glob("*.json") if not g.stem.endswith(SUFFIX_SKIP)
        ]
        format_log_earliest_dates = article_format_log.earliest_dates_by_asin(all_stems)
        format_log_asin_origin_pool = article_format_log.load_asin_origin_pool(
            pathlib.Path("data/analytics/asin_origin.jsonl")
        )
        format_log_previous_states = article_format_log.load_last_states(format_log_path)
        format_log_target_date = datetime.now(timezone.utc).date().isoformat()
        format_log_snapshot = article_format_log.is_first_of_month(
            format_log_path, format_log_target_date
        )

    render_winners = _winning_stems(src_path)  # #2711: newest body per ASIN only
    for f in sorted(src_path.glob("*.json")):
        if f.stem.endswith(SUFFIX_SKIP):
            continue
        if f.stem not in render_winners:
            print(f"  SKIP (superseded by newer body, #2711): {f.name}")
            continue
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            slug = data.get("slug", f.stem)
            legacy_v3 = "narrative" not in data
            if legacy_v3:
                data.setdefault("narrative", {k: "" for k in (
                    "lead", "why_this_product", "gift_appeal",
                    "daily_use", "safety_note", "closing")})
                data.setdefault("persona_fit", {})
                data.setdefault("faq", [])
                data.setdefault("keywords", [])
                skipped_legacy += 1
            # Jules 由来の youtube_embeds に dict でない要素 (裸の URL 文字列等)
            # が混ざっていると、テンプレの {{ vid.title }} が str.title の束縛
            # メソッドに解決されて生成 markdown が壊れる。provenance を数える前
            # に潰しておく (全要素が落ちたら「Jules 由来は無い」扱いにして
            # per_asin フォールバックに引き継ぐ)。
            _normalize_youtube_embeds(data)
            # フォールバック実行前の Jules 由来データの存在有無を記録
            has_jules_yt = bool(data.get("youtube_embeds"))
            has_jules_news = bool(data.get("news"))
            has_jules_books = bool(data.get("books"))
            has_jules_omcha = bool(data.get("omcha_related"))

            _merge(data, _load_optional_json(src_path / f"{slug}.seo.json"), SEO_KEYS)
            # #165 T16: 書き直しの台帳に行がある ASIN は、題・商品名・公開日を書き直し前の値に
            # する (メモリ上だけ。JSON は書き換えない)。以降の H1・og:title・JSON-LD・
            # seo_title・H2 (product.name)・front matter の date はすべてこの値から作られる。
            # redated の判定は本体の date を使う (書き直しで date が新しくなったかの記録)。
            body_date = data.get("date")
            rewrite_ident = rewrite_identities.get(_resolve_page_asin(data.get("product"), slug))
            if rewrite_ident is not None:
                rewrite_identity.apply(data, rewrite_ident)
                rewrite_identity_applied += 1
            # #7957 (#7955 A-4): 公式の手順 (official_howto.json の reviewed steps) が
            # 無いページでは「遊び方は？」「使い方は？」の FAQ を出さない。Jules の faq と
            # FAQ サイドカーの faq_extended の両方が「遊び方」を問いに立てて手順ゼロで
            # 答えていた (B0H4PQ29JS)。JSON-LD (FAQPage) もこの後で同じ faq から作られる。
            _howto_obj = official_howto.load(_resolve_page_asin(data.get("product"), slug), per_asin_root)
            for _faq_key in ("faq", "faq_extended"):
                data[_faq_key], _dropped = official_howto.filter_howto_faq(data.get(_faq_key), _howto_obj)
                howto_faq_dropped += _dropped
            # 記事本体の faq とサイドカーの faq_extended を 1 本にして表示と JSON-LD に使う
            # (faq_extended があると faq が出なかった。#11865)。
            _prod = data.get("product")
            data["faq_merged"] = faq_merge.merge_faq(
                data.get("faq"), data.get("faq_extended"),
                [_prod.get("name") if isinstance(_prod, dict) else None],
                age_shown=bool((data.get("persona_fit") or {}).get("age_range")),
                stats=faq_merge_stats,
            )
            # #9217: メーカー公表の年齢を確かめてある商品で「公式の対象年齢の記載は
            # ありません」と答える FAQ は古い (冒頭はメーカー公表の年齢を出す)。外す。
            if override_age_months(data) is not None:
                data["faq_merged"] = [
                    q for q in data["faq_merged"]
                    if not faq_says_no_official_age({"faq": [q]})
                ]
            # 価格の補完。🆚 / 💴 のカードの点数 (_build_article_index) も同じ関数を
            # 通すので、ここに手順を足すときは _apply_price_inputs の中に足す。
            overlay_src, amazon_discontinued, unpriced_cleared = prepare_prices(data)
            if overlay_src:
                price_overlay_stats[overlay_src] += 1
            else:
                price_overlay_stats["none"] += 1
            if data.get("price_body_stale"):
                price_overlay_stats["body_stale"] += 1
            if unpriced_cleared:
                price_overlay_stats["unpriced_cleared"] += 1
            _attach_price_history(data, price_history_root, price_watch_history_root,
                                   price_watch_latest_path)
            # #2812: Jules の画像ハルシネーション (404) を防ぐため、検証済み
            # amazon.json の画像で product.image を強制上書きしてから gallery を補完。
            image_overwritten = _enforce_amazon_image(data, raw_amazon_index, per_asin_root)
            _backfill_product_images(data, raw_amazon_index, per_asin_root)
            if _attach_amazon_specs(data, raw_amazon_index, per_asin_root):
                amazon_spec_added += 1
            # navi-brain#291: 紙の絵本は点を付けず「この絵本の選びどころ」を出す
            _book_product = data.get("product") if isinstance(data.get("product"), dict) else {}
            data["book_guide"] = picture_book_guide.view(
                _book_product.get("asin"), _book_product.get("target_age"))
            data["no_score"] = no_score_items.is_no_score(_book_product.get("asin"))
            data["safety_words"] = None if data["no_score"] else safety_words.view(data)
            _override_competitive_analysis(data, per_asin_root, retired_asins)
            _fallback_news_books(data, per_asin_root)
            _fallback_youtube_embeds(data, per_asin_root)
            _normalize_youtube_embeds(data)
            _attach_omcha_related(data, per_asin_root)
            _attach_source_highlights(data, per_asin_root)
            _attach_internal_links(data, article_index, site_base_path)
            # navi-brain#287 D: 一覧にある注意文を外す・差し替える (構造化データも同じ文から作るので、その前に)
            hidden_n += hidden_sentences.apply(data, hidden_list.get(_resolve_page_asin(data.get("product"), slug)))
            # navi-brain#165 T2: 🆚 似た商品 / 💴 同じ価格帯 は自記事の点数 (fresh_sr) が
            # 要るので、下で fresh_sr を出した後に選ぶ (_fill_jsonld / 価格の補完は
            # competitive_analysis・same_price_band を読まない)。
            _fill_jsonld(data)
            # 価格を触る処理 (badges / market / discontinued / history) が
            # 出揃った後に、テンプレートが読む price キーの欠損を埋める。
            _normalize_price_entries(data)

            # 統計データの集計
            _po = data.get("product")
            asin_for_manifest = _po.get("asin") if isinstance(_po, dict) else ""
            per_article_fallbacks: dict[str, str] = {}

            def _update_stats(key: str, has_jules: bool, has_final: bool) -> None:
                if has_jules:
                    stats[key]["primary"] += 1
                    per_article_fallbacks[key] = "primary"
                elif has_final:
                    stats[key]["fallback"] += 1
                    per_article_fallbacks[key] = "fallback_used"
                else:
                    stats[key]["missing"] += 1
                    per_article_fallbacks[key] = "missing"

            _update_stats("youtube", has_jules_yt, bool(data.get("youtube_embeds")))
            _update_stats("news", has_jules_news, bool(data.get("news")))
            _update_stats("books", has_jules_books, bool(data.get("books")))
            _update_stats("omcha", has_jules_omcha, bool(data.get("omcha_related")))
            # #2812: amazon.json 検証済み画像で上書きが発生したら記録 (観察用)。
            if image_overwritten:
                per_article_fallbacks["image"] = "amazon_enforced"
            # Amazon 消滅 ASIN (snapshot status=gone) の取り扱い終了表示 (2026-07-07)。
            if amazon_discontinued:
                per_article_fallbacks["amazon"] = "discontinued"
                discontinued_count += 1

            if asin_for_manifest:
                by_asin[asin_for_manifest] = {"fallbacks": per_article_fallbacks}

            _meta_re = re.compile(r"\s*[(（]\s*\d+\s*字\s*[)）]\s*$")
            if isinstance(data.get("narrative"), dict):
                for k in ("lead", "why_this_product", "gift_appeal", "daily_use", "safety_note", "closing", "how_to_choose"):
                    v = data["narrative"].get(k)
                    if isinstance(v, str):
                        v = _meta_re.sub("", v).strip()
                    # 生の ASIN コードは読者に意味がないので落とす (str/list 両対応)。
                    # how_to_choose は配列で来ることが多く、上の 字数メタ除去は
                    # str しか見ていなかったため配列側は素通りしていた。
                    v = _strip_inline_asin_codes(v)
                    if k == "lead":
                        v = _strip_lead_prices(v)
                    elif k == "closing":
                        v = _drop_closing_price_sentences(v)
                    elif k in _PRICE_DROP_SECTIONS:
                        v = _drop_price_sentences(v, keep_positions=True)
                    if v is not None and k in data["narrative"]:
                        data["narrative"][k] = v
                safety_words.drop_unsupported_praise(data, data["safety_words"])
            v = data.get("editorial_comment")
            if isinstance(v, str):
                data["editorial_comment"] = _meta_re.sub("", v).strip()
            # navi-brain#239: 発売前に書かれた「〜日に発売予定の」を、発売日を過ぎたら
            # 過去の言い方にする (日付がすぐ前にある言い回しだけ・JST の今日と比べる)。
            # 内部リンクの逐語一致より前に直す。
            _, n_tense = release_tense.apply(data, release_today)
            if n_tense:
                release_tense_stats["phrases"] += n_tense
                release_tense_stats["articles"] += 1
            # #11926: 冒頭から金額を外した結果、本文のどこにも金額が残らない記事では
            # 「本文中に書かれた価格は執筆時点のものです」の注記が指す先が無くなるので出さない。
            if data.get("price_body_stale") and not _body_has_price(data):
                data["price_body_stale"] = False

            # #3332 N3 消費側: 逐語一致検証はレンダリングされる最終テキストに対して
            # 行う必要があるため、narrative クリーンアップの後・template.render の前に呼ぶ。
            links_injected, links_dropped = _inject_internal_links(
                data, article_index, site_base_path
            )
            internal_links_injected_total += links_injected
            internal_links_dropped_total += links_dropped
            # navi-brain#241: 価格の文で丸ごと空いた段落 ("") を、内部リンクの挿入の後に詰める
            _compact_empty_paragraphs(data.get("narrative"))
            _apply_story(data)

            # #1107: enrichment + 価格 backfill 後の data から ScoreResult を 1 回だけ算出し、
            # 本文 (data["score"]) と frontmatter (_frontmatter_meta) で再利用する
            # (本文 / frontmatter 用の calculate_score 呼出を 2 回 → 1 回に削減)。
            # 注: _build_article_index 側は raw JSON 由来の cross-article カード用スコアを
            # 別途算出しており、価格 backfill 前の値を持つため再利用不可。
            fresh_sr: ScoreResult | None = None
            product_obj = data.get("product")
            if isinstance(product_obj, dict):
                raw_brand_for_score = product_obj.get("brand")
                if raw_brand_for_score and not data["no_score"]:
                    try:
                        fresh_sr = calculate_score(
                            data,
                            normalize_brand(raw_brand_for_score),
                            asin=product_obj.get("asin"),
                        )
                    except Exception:
                        fresh_sr = None

            # navi-brain#165 T1: 総合が低い記事の強い推奨を弱める (点数と矛盾させない)。
            # closing の定型句は中立の固定文に、ほかは「自信を持って」などの強める語だけを外す。
            # 語を外すだけなので、内部リンク (_inject_internal_links) の挿入の後でよい。
            # 安全性の言い切りは自動で書き換えず数えるだけ。
            score_view = score_claims.view_from_result(fresh_sr) if fresh_sr is not None else None
            if score_claims.soften_low_score_claims(data, score_view):
                score_claim_stats["closing_replaced"] += 1
            if score_claims.find_claims(data, score_view):
                score_claim_stats["remaining"] += 1

            # #1111: テンプレへは data["score"] を直接渡す (旧 product.ivs_detail の
            # in-place mutation = _sync_ivs_for_render は廃止)。
            # #1124: product.ivs_score の上書きも廃止 (frontmatter は
            # _frontmatter_meta が fresh_sr を直接参照する)。残る副作用は
            # レビュー CTA URL の付与のみ。
            if fresh_sr is not None or data["no_score"]:
                if fresh_sr is not None:
                    data["score"] = {"total_100": fresh_sr.total_100}
                if isinstance(product_obj, dict):
                    asin_for_review = product_obj.get("asin")
                    # 取り扱い終了 (snapshot status=gone) の dp ページは 404 なので
                    # レビュー CTA は付けない。
                    if asin_for_review and not amazon_discontinued:
                        product_obj["amazon_review_url"] = (
                            f"https://www.amazon.co.jp/dp/{asin_for_review}"
                            f"/?tag={amazon_partner_tag}#customerReviews"
                        )
            # navi-brain#165 T2: 関連のおすすめ。自記事の点数は記事ページに出す点
            # (data["score"] と同じ fresh_sr) に揃える。年齢・種類の条件は共通。
            _recommend_nearby_competitors(
                data, article_index, site_base_path, amazon_partner_tag,
                self_score=fresh_sr.total_100 if fresh_sr is not None else None,
            )
            if not data["no_score"]:
                _attach_compare_url(data, site_base_path)
                _recommend_same_price_band(data, article_index, site_base_path)
            elif data["book_guide"] is not None:  # 紙の絵本は点数の比較表・同じ価格帯のおもちゃの代わりに、近い絵本を出す
                _recommend_related_books(data, article_index, site_base_path, amazon_partner_tag)
            _recommend_next_steps(data, article_index, site_base_path)
            _recommend_alternatives(
                data, article_index, site_base_path,
                fresh_sr.total_100 if fresh_sr is not None else None,
            )
            _recommend_in_stock_alternatives(data, article_index, site_base_path,
                                             watch_buyable, semantic_neighbors, watch_states)
            if data["book_guide"] is not None or not data["no_score"]:
                _recommend_future_age(data, article_index)  # おもちゃではない品に「次のおもちゃ」は出さない
            _recommend_series_siblings(data, article_index, site_base_path,
                                       self_score=fresh_sr.total_100 if fresh_sr is not None else None)
            # front matter の toy_types (📚 関連の種類の条件)。索引と同じ判定
            data["toy_types"] = _rel_self_profile(data, article_index)["types"]

            # 年齢別発達段階目安データのマッピング
            target_age_raw = ""
            if isinstance(product_obj, dict):
                target_age_raw = product_obj.get("target_age")
            if not target_age_raw and isinstance(data.get("persona_fit"), dict):
                target_age_raw = data["persona_fit"].get("age_range")

            age_months = _parse_age_min_months_or_none(target_age_raw)
            if is_seasonal_decoration(*seasonal_names(data)):
                age_months = None  # 節句・正月の飾り物に発達の目安は出さない (#9186)
            override = override_age_months(data)
            if override is not None:
                age_months = override
            # おもちゃの遊び方 (ベッドメリー等) の目安なので、点を付けない品には出さない (navi-brain#291)
            development_stage = (None if data["no_score"]
                                 else _get_development_stage(age_months, stages_data))
            if development_stage:
                data["development_stage"] = development_stage

            # omcha-ops#19 P2: 0 歳台の記事だけ、価格の欄の後にらくらくベビーの案内を出す。
            data["baby_registry"] = _build_baby_registry_context(
                target_age_raw, baby_registry_url, override
            )
            data["baby_registry_offer"] = baby_registry_offer

            # テンプレートへ slug を渡す (Issue #515 の報告フラグは #12830 系の見直しで外した)。
            data["slug"] = slug
            page_asin = _resolve_page_asin(data.get("product"), slug)
            # #1980: query_intent_map にこのページの主要検索意図があれば post.md.j2 の
            # cta_layout 分岐 (購入 CTA の掲載位置) に渡す。未検出なら None のままで
            # テンプレ側は従来位置に fallback する。
            if query_intent_map:
                data["cta_layout"] = query_intent_map.get(f"/products/{page_asin.lower()}/")

            # #2686 / #4964 / #7953: 「どこで買える/在庫」記事型。ロールアウト日
            # 以降 かつ (今日の在庫文言が classify 可能 または history 上で
            # ロールアウト日以降に一度でも classify 可能だった = sticky) の
            # 記事だけ新型 (決定的生成) を適用する。既存記事は
            # is_stock_format_eligible が False を返すため一切変化しない。
            stock_title_override: str | None = None
            data["stock_where_to_buy"] = None
            # #165 T16: 在庫型かは印を付けた時点の記事の date で保つ。
            # first_date は front matter の初回公開日として別に使う。
            stock_date = ((rewrite_ident.recorded_date or rewrite_ident.first_date or data.get("date"))
                          if rewrite_ident else data.get("date"))
            if page_asin and where_to_buy_format.is_stock_format_eligible(
                page_asin, stock_date, stock_index,
                history_root=price_watch_history_root,
                price_history_root=price_history_root,
            ):
                stock_obs_today = stock_status.resolve_stock(
                    page_asin, stock_index, per_asin_root=per_asin_root,
                )
                # #7953: 今日 unknown なら history (日次/週次 2 レーン) の最後の
                # 分類可能な観測へ sticky にフォールバックする
                # (日付つきの最終観測で埋める)。
                stock_obs, sticky_meta = where_to_buy_format.resolve_effective_observation(
                    page_asin, stock_obs_today,
                    history_root=price_watch_history_root,
                    price_history_root=price_history_root,
                )
                product_prices = (data.get("product") or {}).get("prices")
                purchase_options = stock_status.resolve_purchase_options(product_prices, stock_obs)
                product_name = (data.get("product") or {}).get("name") or data.get("title") or ""
                data["stock_where_to_buy"] = where_to_buy_format.build_stock_block(
                    product_name, stock_obs, purchase_options,
                    price_history_root=price_history_root,
                    price_watch_root=price_watch_history_root, asin=page_asin,
                    sticky_meta=sticky_meta,
                )
                # navi-brain#278: 紙の絵本はどこでも買えるので、題は書き手のもの (何歳から・選び方)
                # を使う。在庫と価格の欄はそのまま出す。
                if not toy_type.is_trial_book(page_asin):
                    stock_title_override = where_to_buy_format.build_title(product_name, purchase_options)
                    stock_title_applied += 1

            # #7959 (#7955 C 改訂版): 「📘 公式の取扱説明書・遊び方」ブロック。
            # official_howto.json に url が無いページでは None のままなので、
            # このページの出力は一切変化しない (受け入れ条件: バイト単位で同じ)。
            # _howto_obj は上の FAQ フィルタ (#7957 A-4) で同じ slug 用に読んだもの
            # を再利用する (page_asin は _resolve_page_asin の同一結果)。
            data["official_howto_block"] = official_howto_format.build_official_howto_block(
                _howto_obj
            )
            if data["official_howto_block"] is not None:
                official_howto_block_applied += 1
                if data["official_howto_block"]["has_steps"]:
                    official_howto_block_with_steps += 1
            # #7954: 記事型ログ用の状態を記録する (--format-log 指定時のみ)。
            # _howto_obj は #7957 (上の FAQ フィルタ) で既にこの記事分をロード済みの
            # ものを再利用する (official_howto.json を 2 回読まない)。
            if format_log_path is not None and page_asin:
                if official_howto.has_reviewed_steps(_howto_obj):
                    _howto_state = "steps"
                elif official_howto.has_official_url(_howto_obj):
                    _howto_state = "link"
                else:
                    _howto_state = "none"
                format_log_current_states[page_asin] = {
                    "format": "stock" if stock_title_override else "legacy",
                    "official_howto": _howto_state,
                    "redated": article_format_log.compute_redated(
                        page_asin,
                        body_date,
                        format_log_asin_origin_pool.get(page_asin),
                        format_log_earliest_dates.get(page_asin),
                    ),
                }

            data["amazon_partner_tag"] = amazon_partner_tag
            # navi-brain#165 T3/T4: 購入ボタンの行き先と 💴 の見出し。表示だけに使い、
            # front matter / JSON-LD には入れない。
            last_stock, price_only = _last_stock(page_asin, stock_index, per_asin_root,
                                                 price_watch_history_root, price_history_root)
            amazon_entry = ((data.get("product") or {}).get("prices") or {}).get("amazon")
            if isinstance(amazon_entry, dict):
                price_box.sync_stock(amazon_entry, last_stock, price_only)
            data["buy_offer"] = _resolve_buy_offer(data)
            _build_next_cards(data, article_index, site_base_path, watch_buyable, semantic_neighbors,
                              self_score=fresh_sr.total_100 if fresh_sr is not None else None)
            data["price_box"] = {
                "answer": price_box.answer(data, _price_checked_on),
                "low": price_box.low_stock(data, last_stock),
                "cards": price_box.cards(data, _price_checked_on),
                "table": price_box.table(data, store_offers_index.get(page_asin or ""), _price_checked_on),
                "in_store": price_box.in_store(data, price_box.load_jan(per_asin_root, page_asin or "")),
            }
            # navi-brain#301: 題で「どこで買える？」と言うページだけ、店の答えを冒頭と検索の説明文に出す
            data["store_answer"] = store_answer.build(
                data, store_offers_index.get(page_asin or ""), last_stock, _price_checked_on,
            ) if stock_title_override else None
            if (data["store_answer"] or {}).get("has_amazon") and (data["price_box"]["low"] or {}).get("kind") == "oos":
                data["price_box"]["low"] = None     # 「Amazon は在庫切れ」は答えの行に入っている
            # #9217: FAQ が「公式の対象年齢の記載は無い」と答えている記事は、冒頭の
            # 「対象年齢：」を「対象年齢（目安）：」と書く。表示だけに使う。
            data["age_is_estimate"] = age_is_estimate(data)
            # メーカー公表の年齢 (data/age_overrides.json) があれば、冒頭はそれを出す
            data["age_override_label"] = override_age_label(data)
            data["age_override_source"] = override_age_source(data)
            # 確認済みの年齢が無いときの冒頭の年齢。商品カードと同じ下限にそろえる
            data["persona_age_text"] = _persona_age_text(data)
            # navi-brain#293 案3: 冒頭の箱の図 (買い時・分析結果・わが家に合う？・絵本の帯)
            raw_brand = str((data.get("product") or {}).get("brand") or "")
            data["panel"] = decide_panel.build(
                data, fresh_sr, asin=page_asin or "", age_months=_resolve_age_min_months(data),
                usual=usual_scores, book_guide=data.get("book_guide"), repo_root=raw_root.parent.parent,
                brand=brand_display_name(raw_brand, normalize_brand(raw_brand)) if raw_brand else "")
            data["panel"]["gauge"] = _price_gauge(data, page_asin, price_watch_history_root.parent, price_history_root,
                                                  last_stock)
            if data.get("price_history"):
                price_chart.add_usual(data["price_history"]["chart"], (data["panel"]["gauge"] or {}).get("usual"))
                if isinstance(amazon_entry, dict) and _buy_entry_out_of_stock("amazon", amazon_entry):
                    price_chart.set_out_of_stock(data["price_history"], (last_stock or {}).get("day"))
            # #165 T16: 書き直しで消えた旧 slug の転送 (rewrite_ledger の old_slug すべてと台帳の slug)
            old_aliases = rewrite_identity.old_slug_aliases(page_asin, slug, rewrite_old_slugs, rewrite_ident)
            if old_aliases:
                rewrite_alias_pages += 1
            md_body = template.render(**data)
            # omcha-ops#19 P1: テンプレ/本文のどこを経由した Amazon リンクでも
            # tag= を持たせる最後の一点 (_force_amazon_partner_tag の comment 参照)。
            md_body = _force_amazon_partner_tag(md_body, amazon_partner_tag)
            md_body = _force_vc_site_ids(md_body, vc_sid, vc_pid)
            # #4826 項目 4: 旧 <slug>.quality.json sidecar による draft 判定は廃止。
            # draft は --gate で**その場で評価した**スコアだけで決める (下記)。
            draft = False
            fm_meta = _frontmatter_meta(
                data, slug, draft, git_history, f,
                score_result=fresh_sr, query_intent_map=query_intent_map,
                canonical_overrides=canonical_overrides,
                no_search_asins=no_search_asins,
                stock_title_override=stock_title_override,
                asin_redirect_map=asin_redirect_map,
                extra_aliases=old_aliases,
                rewrite_ident=rewrite_ident,
                has_official_howto=official_howto.has_official_url(_howto_obj),
            )
            if fm_meta.get("cta_layout"):
                cta_layout_applied += 1
            post = frontmatter.Post(md_body, **fm_meta)

            out_file = dst_path / f"{slug}.md"
            out_file.write_text(frontmatter.dumps(post, width=10000), encoding="utf-8")
            # 特集・/price/・ブランドのページが同じ点数を出すように書き出す (page_scores.py)
            _score_entry = page_scores.entry_from_meta(fm_meta)
            _score_asin = str(_resolve_page_asin(data.get("product"), slug) or "").upper()
            if _score_entry is not None and _score_asin:
                rendered_scores[_score_asin] = _score_entry
            card_chart = price_chart.card(data.get("price_history"))
            if card_chart and _score_asin:
                card_charts[_score_asin] = card_chart
            tag = "  [DRAFT: low quality]" if draft else ""

            if args.gate and evaluate_article is not None:
                report = evaluate_article(
                    f, schema, out_file,
                    rakuten_idx=rakuten_matched_index,
                    yahoo_idx=yahoo_matched_index,
                )
                if args.min_score > 0 and report.total_score < args.min_score and not draft:
                    post.metadata["draft"] = True
                    out_file.write_text(frontmatter.dumps(post, width=10000), encoding="utf-8")
                    tag = f"  [DRAFT: score {report.total_score} < {args.min_score}]"
                else:
                    tag += f"  [score {report.total_score}]"

            legacy_tag = "  [legacy v3 fallback]" if legacy_v3 else ""
            print(f"Rendered: {out_file}{tag}{legacy_tag}")
            rendered += 1
        except Exception as e:
            print(f"Error processing {f}: {e}")

    if page_scores_out is not None:
        written = page_scores.write(rendered_scores, page_scores_out)
        print(f"page_scores: {len(rendered_scores)} ASIN(s) written to {written}")
        # 点数と同じ条件 (本番と同じ入出力) のときだけ、同じ場所に書く
        written = price_chart.write_cards(card_charts, page_scores_out.with_name("price_sparks.json"))
        print(f"price_sparks: {len(card_charts)} ASIN(s) written to {written}")

    # #7954: 記事型ログ (差分行 or 月初スナップショット) の書き出し。
    format_log_rows_written = 0
    if format_log_path is not None:
        format_log_rows = article_format_log.build_rows(
            format_log_current_states, format_log_previous_states,
            format_log_target_date, format_log_snapshot,
        )
        format_log_rows_written = article_format_log.append_rows(format_log_path, format_log_rows)
        print(
            f"article_format_log (#7954): {format_log_rows_written} row(s) appended to "
            f"{format_log_path}{' (monthly snapshot)' if format_log_snapshot else ''}"
        )

    # data/build_manifest.json の出力
    manifest_dir = pathlib.Path("data")
    manifest_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "built_at": datetime.now().astimezone().isoformat(),
        "total": rendered,
        "summary": {
            "youtube": stats["youtube"],
            "news": stats["news"],
            "books": stats["books"],
            "omcha": stats["omcha"],
            # #3332 N3 消費側: internal_link_suggestions の注入/drop 集計。
            "internal_links": {
                "injected": internal_links_injected_total,
                "dropped": internal_links_dropped_total,
            },
            # #4007: Amazon 価格をどの観測レーンで上書きしたかの内訳。
            # none が増えたら日次レーン (price_watch) の停止を疑う。
            "price_overlay": price_overlay_stats,
        },
        # #677: per-ASIN の fallback breakdown。`gh run view` から個別 ASIN の
        # 状態をドリルダウン確認するために残す。
        "by_asin": by_asin,
    }
    try:
        (manifest_dir / "build_manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2),
            encoding="utf-8"
        )
    except Exception as e:
        print(f"Failed to write build_manifest.json: {e}")

    # GITHUB_STEP_SUMMARY への出力
    import os
    summary_env = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_env:
        def _pct(val: int, total: int) -> str:
            return f"{val} ({val / total * 100:.1f}%)" if total > 0 else "0 (0.0%)"

        def _cov_pct(primary: int, fallback: int, total: int) -> str:
            return f"{(primary + fallback) / total * 100:.1f}%" if total > 0 else "0.0%"

        summary_md = f"""
## Build Manifest ({rendered} articles)

| Media Type | Primary (Jules) | Fallback (Cache) | Missing | Coverage |
| :--- | :---: | :---: | :---: | :---: |
| **YouTube** | {_pct(stats['youtube']['primary'], rendered)} | {_pct(stats['youtube']['fallback'], rendered)} | {_pct(stats['youtube']['missing'], rendered)} | {_cov_pct(stats['youtube']['primary'], stats['youtube']['fallback'], rendered)} |
| **News** | {_pct(stats['news']['primary'], rendered)} | {_pct(stats['news']['fallback'], rendered)} | {_pct(stats['news']['missing'], rendered)} | {_cov_pct(stats['news']['primary'], stats['news']['fallback'], rendered)} |
| **Books** | {_pct(stats['books']['primary'], rendered)} | {_pct(stats['books']['fallback'], rendered)} | {_pct(stats['books']['missing'], rendered)} | {_cov_pct(stats['books']['primary'], stats['books']['fallback'], rendered)} |
| **omcha** | {_pct(stats['omcha']['primary'], rendered)} | {_pct(stats['omcha']['fallback'], rendered)} | {_pct(stats['omcha']['missing'], rendered)} | {_cov_pct(stats['omcha']['primary'], stats['omcha']['fallback'], rendered)} |
"""
        try:
            with open(summary_env, "a", encoding="utf-8") as sf:
                sf.write(summary_md)
        except Exception as e:
            print(f"Failed to write GITHUB_STEP_SUMMARY: {e}")

    msg = f"\nDone. {rendered} post(s) rendered."
    if discontinued_count:
        msg += f" {discontinued_count} rendered as Amazon 取り扱い終了 (snapshot status=gone)."
    if skipped_legacy:
        msg += f" {skipped_legacy} rendered as legacy v3 fallback (regenerate via Jules)."
    print(msg)
    print(f"cta_layout applied: {cta_layout_applied} page(s)")
    print(
        f"internal_links: {internal_links_injected_total} injected / "
        f"{internal_links_dropped_total} dropped"
    )
    print(
        f"score_claims: 強い推奨の置き換え {score_claim_stats['closing_replaced']} 記事 / "
        f"点数と食い違う言い切りが残る {score_claim_stats['remaining']} 記事 "
        f"(一覧は scripts/audit_score_claims.py)"
    )
    print(
        f"release_tense: 発売日を過ぎた「発売予定」を {release_tense_stats['phrases']} か所 / "
        f"{release_tense_stats['articles']} 記事で過去の言い方に"
    )
    print(
        f"price_overlay: {price_overlay_stats['price_watch']} price_watch / "
        f"{price_overlay_stats['per_asin']} per_asin / "
        f"{price_overlay_stats['none']} no observation "
        f"({price_overlay_stats['body_stale']} flagged 本文価格乖離, "
        f"{price_overlay_stats['unpriced_cleared']} 凍結価格を無価格化)"
    )
    print(f"amazon_specs: {amazon_spec_added} 記事の基本スペック表にピース数・人数・時間・大きさ・重さを補った")
    print(f"stock_title (#2686): {stock_title_applied} page(s) rendered with 「どこで買える」format")
    print(
        f"rewrite_identity (#165 T16): 元の題・商品名・date で出した記事 {rewrite_identity_applied} / "
        f"旧 slug の転送を足した記事 {rewrite_alias_pages}"
    )
    print(f"hidden_sentences (navi-brain#287): {hidden_n} 箇所を外した・差し替えた / 一覧 {len(hidden_list)} 記事")
    print(f"howto_faq (#7957): {howto_faq_dropped} FAQ item(s) dropped (no reviewed official steps)")
    print(
        f"faq_merge (#11865): added={faq_merge_stats.get('added', 0)} "
        f"dup_dropped={faq_merge_stats.get('dup_dropped', 0)} "
        f"dynamic_dropped={faq_merge_stats.get('dynamic_dropped', 0)} "
        f"stock_dropped={faq_merge_stats.get('stock_dropped', 0)} "
        f"age_dropped={faq_merge_stats.get('age_dropped', 0)} "
        f"where_kept={faq_merge_stats.get('where_kept', 0)} "
        f"cap_dropped={faq_merge_stats.get('cap_dropped', 0)}"
    )
    print(
        f"official_howto_block (#7959): {official_howto_block_applied} page(s) "
        f"(steps: {official_howto_block_with_steps})"
    )


if __name__ == "__main__":
    main()
