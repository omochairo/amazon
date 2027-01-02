#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""repoless Jules セッション用プロンプトの組み立て (GitLab 移行 フェーズ2)。

旧 03-invoke-jules.yml は Jules が GitHub リポジトリを clone して data/raw/* を
直接読む前提だった。repoless (リポジトリ非接続) では読めないため、対象 ASIN の
データスライスをプロンプトに同梱する方式に置換する。

ベースは PoC v3 プロンプト (quality_gate 99/100 で合格した構成)。
設計: docs/gitlab-migration-design.md §4.3

同梱スライス:
- data/raw/amazon.json の対象 ASIN エントリ (無ければ per_asin/<ASIN>/amazon.json
  の item — 楽天ランキング由来 ASIN, #810 Phase 1.5)
- rakuten_matched / yahoo_matched の matched_asin 一致エントリ
- data/raw/per_asin/<ASIN>/*.json (*.raw.json は除く)
- AGENTS.md 全文 (リポジトリ操作系の §1/2/5 は INTRO で置き換えを宣言)
- jules/PROMPT_TEMPLATE.md 全文
- GSC 実流入クエリ注記 (#2953 B案 / #1329 記事版, build_asin_query_context.py 経由。
  03-invoke-jules.yml とのパリティ維持。取得失敗/データ無しは best-effort で空文字)
- 監査不足観点注記 (#2995 消費側② Phase 3 / #3203 Phase 1-C, data/analytics/
  answerability_audit.json 経由。取得失敗/該当 ASIN 無しは best-effort で空文字)
- 体験談供給レーン注記 (#3203 Phase 2, per_asin/<ASIN>/experience.json 経由。
  snippets 0 件/ファイル無しは best-effort で空文字)
- 購入者の声の注記 (navi-brain#185 U3, hugo/data/voices/<ASIN>.json か
  per_asin/<ASIN>/muse_voices.json。無い・期限切れは空文字。出典にはしない)

注意: グローバル data/raw/youtube.json は ASIN 紐付けが無い (title/url のみ) ため
同梱しない。per_asin/<ASIN>/youtube.json 側を使う。

使い方:
    python scripts/build_jules_prompt.py --asin B0XXXXXXXX [--out prompt.txt]

--print-note {audit,experience} モード (#3203 未配線修正・2026-07-16):
    03-invoke-jules.yml (GitHub 接続ありの主力ワークフロー・6時間毎 cron) から
    高頻度に呼ばれる軽量 CLI。_audit_note(asin) / _experience_note(asin) の
    戻り値だけを stdout に出力して即終了する (build_prompt() のフルパイプライン・
    AGENTS.md / jules/PROMPT_TEMPLATE.md 読み込みは実行しない)。
    例: python scripts/build_jules_prompt.py --asin B0XXXXXXXX --print-note audit
"""
import argparse
import glob
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    from source_rules import required_non_sales_sites
except ModuleNotFoundError:  # package 形式
    from scripts.source_rules import required_non_sales_sites

import experience_rejects  # noqa: E402
from filter_raw_per_asin import exclude_title_only  # noqa: E402
import video_rejects  # noqa: E402

JST = timezone(timedelta(hours=9))


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def _jload(path):
    return json.loads(_read(path))


def _jdump(obj):
    return json.dumps(obj, ensure_ascii=False, indent=1)


def _info_note(asin):
    """#1600 Phase 1: 第三者情報量に応じた水増し禁止の動的注記 (03 の INFO_NOTE 移植)。"""
    try:
        import score_per_asin_info as sc
        info = sc.score_asin(asin)
    except Exception as e:  # スコア計算失敗は生成を止めない (03 と同じ best-effort)
        print(f"warning: info scoring failed, using sparse note: {e}", file=sys.stderr)
        info = {}
    band = info.get("band", "unknown")
    news = info.get("news_sources", 0)
    yt = info.get("youtube", 0)
    bk = info.get("books", 0)
    if band == "ok":
        return (f"【事前収集ソースの量】: 十分 (媒体{news} / 動画{yt} / 書籍{bk})。"
                "同梱の per_asin データ (news/youtube/books/competitors) の一次ソースを優先して根拠を固めてください。")
    return f"""【事前収集ソースの量】: 乏しい (媒体{news} / 動画{yt} / 書籍{bk})。この商品は第三者情報が少ない品です。
- 確認できない仕様・効果・受賞歴・口コミを創作して字数を埋めること (水増し) を**禁止**します。裏取りできない記述は書かないでください。
- 出典の弱い一般論で分量を稼ぐより、確認できた事実だけで簡潔にまとめる方を優先してください (本文 minLength は安全網であって目標値ではありません)。
- sources には実在し検証可能な URL のみ記載。検索エンジンの結果ページ URL は出典にしないでください。"""


# #165 T16: 書き直しの記事では、サイトは元の title と商品名で表示する (build_post が
# data/analytics/rewrite_identity.jsonl の値を使う)。「title の検索意図選定にこのクエリを
# 最優先で使え」は title の書き換えを促すので、書き直しでは本文・FAQ・meta_description で
# 答える指示に替える。03-invoke-jules.yml の GSC_NOTE も同じ文面 (パリティ維持)。
GSC_TITLE_LINE_NEW = (
    "- これは読者が実際に検索窓に打った語です。title / meta_description の検索意図選定 "
    "(テンプレート §4 の意図差別化) では、このクエリ群を最優先のシグナルとして使ってください"
)
GSC_TITLE_LINE_REWRITE = (
    "- これは読者が実際に検索窓に打った語です。この記事は書き直しで、サイトでは元の title と"
    "商品名で表示されます。本文・FAQ・meta_description で、これらの検索語と足りない観点に答えてください"
)


def _is_rewrite(asin, articles_dir="data/articles"):
    """その ASIN の記事が既にある (= 今回の生成は書き直し) か。"""
    try:
        import rewrite_queue
        return rewrite_queue.newest_body_slug(asin, articles_dir) is not None
    except Exception:
        return False


def _gsc_note(asin):
    """#2953 B案 (#1329 記事版): GSC 実流入クエリ注記 (03 の GSC_NOTE 移植・パリティ維持)。
    取得失敗/データ無しは best-effort で空文字を返し、生成は止めない。"""
    try:
        import build_asin_query_context as bq
        ctx = bq.build_context(asin)
    except Exception as e:  # スコア計算失敗は生成を止めない (03 と同じ best-effort)
        print(f"warning: gsc query context failed, skipping note: {e}", file=sys.stderr)
        return ""
    if ctx.get("fallback", True):
        return ""
    lines = "\n".join(
        f"- 「{q['query']}」 (表示 {q['impressions']} 回 / 平均掲載順位 {q['position']})"
        for q in ctx.get("queries", [])
    )
    title_line = GSC_TITLE_LINE_REWRITE if _is_rewrite(asin) else GSC_TITLE_LINE_NEW
    return f"""【このページに実際に流入している検索クエリ (GSC 直近4週)】
{lines}
{title_line}
- faq のうち最低 1 問は、上記クエリが示す疑問への直接回答にしてください (クエリの語をそのまま質問文に活かす)
- クエリが示す疑問 (例: 「○○ 対象年齢」「○○ 違い」) に本文が答えていない場合、narrative の該当セクションで必ず回答してください"""


def _audit_note(asin):
    """#2995 消費側② Phase 3: answerability_audit の不足観点をリライトに注入する
    (03 系と同じ best-effort 規律: 失敗/データ無しは stderr warning + 空文字)。"""
    try:
        audit = _jload("data/analytics/answerability_audit.json")
    except Exception as e:
        print(f"warning: answerability audit read failed, skipping note: {e}", file=sys.stderr)
        return ""
    page = None
    for p in audit.get("pages", []):
        if isinstance(p, dict) and p.get("asin") == asin:
            page = p
            break
    if not page:
        return ""
    lines = []
    for q in page.get("queries", []):
        aspects = q.get("missing_aspects") or []
        if not aspects:
            continue
        lines.append(f"- クエリ「{q.get('query', '')}」: {'、'.join(aspects)}")
    if not lines:
        return ""
    joined = "\n".join(lines)
    return f"""【前回記事に不足していた観点 (読者の実検索クエリ監査・必読)】
この商品の既存記事は、実際に検索流入しているクエリに対し以下の観点が不足していると監査されました:
{joined}
- 同梱データ (competitors / news / youtube / books / third_party_sources) で裏取りできる範囲で、これらの観点を本文・FAQ で必ず埋めてください
- 裏取りできない観点は創作せず省いて構いません (創作禁止が優先)"""


def _experience_note(asin, from_file=False):
    """#3203 Phase 2: 体験談供給レーン (experience.json) の使い方注記。
    同梱 per_asin/<ASIN>/experience.json が存在し snippets が 1 件以上のときのみ
    ブロックを返す (03 系と同じ best-effort 規律: 読めない/0件は空文字)。"""
    path = f"data/raw/per_asin/{asin}/experience.json"
    if not os.path.exists(path):
        return ""
    try:
        data = _jload(path)
    except Exception as e:
        print(f"warning: experience.json read failed, skipping note: {e}", file=sys.stderr)
        return ""
    snippets = experience_rejects.drop_rejected(asin, data).get("snippets") if isinstance(data, dict) else None
    # Jules (wf03) はリポジトリのファイルを直接読むので、使わない文の書き出しも伝える。
    # 同梱する経路では外した後の JSON を渡しているので要らない
    heads = [] if not from_file else [str(data["snippets"][i].get("text") or "")[:30]
                                 for i in experience_rejects.rejected_positions(asin, data)]
    if not isinstance(snippets, list) or not snippets:
        return ("" if not heads else
                "【体験談素材 (experience.json)】\n"
                "- この商品の experience.json は、すべて別の商品の話と確かめたものです。使わないでください。")
    rejected_note = ("" if not heads else
                     "\n- 次の書き出しの snippet は別の商品の話と確かめたものです。使わないでください: "
                     + " / ".join(f"「{h}…」" for h in heads))
    return """【体験談素材 (experience.json) の使い方】
- 同梱の per_asin/experience.json はシステムが Web/SNS/レビューから事前収集・検証した体験談素材です。narrative の根拠にはまずこれを使ってください (テンプレート §6.5.4)。
- usable_as が "quote" の snippet は出典付き短引用可、"paraphrase" は集合表現への言い換えのみ可 (原文再現禁止)。
- note が空でない snippet は、実使用対象が本記事の商品と異なるモデル・型番であることを示す注記です。本商品固有の体験として書かず、note の内容 (例: 旧モデルでの使用感) を明記するか、この snippet は使わないでください。""" + rejected_note


# ---------------------------------------------------------------- 購入者の声 (Muse・navi-brain#185 U3)

# 記事がまだ無い商品の声の置き場 (amazon-home-ops の muse_voices.py が書く)。記事ができると
# 同じ中身が hugo/data/voices/<ASIN>.json に移り、商品ページの「購入者の声」欄に出る
VOICES_MATERIAL = "muse_voices.json"
_RELATED_VOICE_RE = re.compile(r"／(?:色違い・別サイズ|旧型・別の版|シリーズ全体)の声$")   # home-ops muse_voices.ABOUT_OTHERS
VOICES_MARK = "【購入者の声 (Muse の調査) の使い方】"
_VOICE_GROUPS = (("good", "良い点"), ("concerns", "気になる点"), ("age", "年齢の実感"))


def voices_material(asin, today=None, hugo_dir="hugo/data/voices", per_dir="data/raw/per_asin"):
    """書き手に渡せる購入者の声 (dict) か None。

    ページに出ている声 (hugo/data/voices) を先に見て、無ければ記事前の置き場 (per_asin) を見る。
    声が 1 件も無い・show_until を過ぎた・読めないものは渡さない (ページに出せない声を材料にしない)。
    """
    today = today or datetime.now(JST).strftime("%Y-%m-%d")
    for path in (os.path.join(hugo_dir, f"{asin}.json"), os.path.join(per_dir, asin, VOICES_MATERIAL)):
        if not os.path.exists(path):
            continue
        try:
            d = _jload(path)
        except (OSError, ValueError) as e:
            print(f"warning: voices read failed, skipping: {path}: {e}", file=sys.stderr)
            continue
        if not isinstance(d, dict) or d.get("asin") != asin:
            continue
        if not any(isinstance(d.get(k), list) and d[k] for k, _ in _VOICE_GROUPS):
            continue
        if str(d.get("show_until") or "") < today:
            continue
        return d
    return None


def _voice_rows(d, key):
    rows = []
    for r in d.get(key) or []:
        if isinstance(r, dict) and str(r.get("text") or "").strip():
            rows.append(f"  - {str(r['text']).strip()}（{r.get('count')} 件・{str(r.get('where') or '').strip()}）")
    return rows


def _voices_note(asin, today=None):
    """Muse が集めた購入者の声を、書き手の判断材料として渡す注記。声が無ければ空文字。"""
    d = voices_material(asin, today=today)
    if not d:
        return ""
    lines = [
        VOICES_MARK,
        "- 下の一覧は、システムが SNS・購入者のブログ・レビューから集めた購入者・利用者の声の集計です (宣伝の投稿は除いてあります)。商品ページには同じ内容が「購入者の声」欄として別に表示されます。",
        "- 使い方: `persona_fit` (向いている人・向いていない人)・`verdict`・`review_signals` で何を重く書くか・`narrative` の注意点と対象年齢の実感を決めるときの判断材料にしてください。声と食い違う評価 (多くの人が不満に挙げている点を長所として書く・合っていないという声が多い年齢に勧める等) をしないでください。",
        "- 本文で触れるときは集合表現にとどめ、件数・引用・投稿の場所は書かないでください (欄に出るので繰り返さない)。言い方は件数に合わせる: 3 件以上は「〜という声が多い」、2 件は「〜という声が複数ある」、1 件は「〜という声もある」まで (1 件の声を傾向として書かない)。",
        "- この一覧は出典になりません (URL がありません)。`sources` に足さない・`supporting_source_ids` の根拠にしないでください。`review_signals` の各要素は今までどおり `sources` にある出典で裏付け、一覧にしか無い声は `review_signals` に入れないでください。",
        "- 価格・値引きの話は一覧から書かないでください。",
    ]
    if any(_RELATED_VOICE_RE.search(str(r.get("where") or "").strip()) for key, _ in _VOICE_GROUPS
           for r in d.get(key) or [] if isinstance(r, dict)):
        # Muse の PROP-005: 色違い・旧型・シリーズの声が増えた。断り無しに書くと、この商品の評価に読める
        lines.append("- 場所の後ろに「／色違い・別サイズの声」「／旧型・別の版の声」「／シリーズ全体の声」と付いた行は、この商品そのものの声ではありません。どの欄で触れるときも、その文の中で「シリーズ全体の声では」「旧型の購入者の声では」のように必ず断ってください。この商品の大きさ・音・不具合・対象年齢を、この行だけを根拠に言い切らないでください。")
    if d.get("subject"):
        lines.append(f"- 声の対象: {d['subject']}")
    for key, label in _VOICE_GROUPS:
        rows = _voice_rows(d, key)
        if rows:
            lines.append(f"{label}:")
            lines += rows
        elif key == "concerns" and d.get("searched_posts"):
            lines.append(f"{label}: {d['searched_posts']} 件の投稿を確認して、不満の声は見つかっていない")
        elif key == "concerns":
            lines.append(f"{label}: まだ確かめられていない (不満が無いという意味ではない)")
    lines.append(f"(集めた範囲: {str(d.get('scope') or '').strip()}・{d.get('collected_on', '')})")
    return "\n".join(lines)


def _first_party_note(asin, no_web=False):
    """#9199 案(b): omcha.jp の実使用記事を出典に使ってよいことの注記。

    この ASIN を主役にした omcha.jp の記事 (first_party_sources.json の role=primary) が
    あるときだけ返す。待ちの判定 (score_per_asin_info.non_sales_material) はこれを
    非販売ソース 1 件として数えているので、ここで渡さないと待ちが解けても sources_v5 で落ちる。
    03-invoke-jules.yml は --print-note first_party で同じ文面を受け取る。
    """
    try:
        import score_per_asin_info as sc
        posts = sc.first_party_posts(asin)
    except Exception as e:
        print(f"warning: first-party posts read failed, skipping note: {e}", file=sys.stderr)
        return ""
    if not posts:
        return ""
    urls = "\n".join(f"- {u}" for u in posts[:3])
    # navi-brain#170: Web を使えない書き手は開いて確かめられないので、抜粋が付いたときだけ使わせる
    check = ("下の【sources の組み立て】で抜粋が付いていれば" if no_web
             else "内容を閲覧ツールで確認したうえで")
    return f"""【おもちゃいろ (omcha.jp) の実使用記事 (出典に使ってよい)】
{urls}
- サイト運営者がこの商品を実際に使って書いた omcha.jp (おもちゃいろ本家) の記事です。販売ページではない一次情報なので、{check} **sources に 1 件まで採用してよい** (title / notes は記事の中身から書く)。
- これは第三者ソースではありません。sources の非販売ソースのうち**少なくとも 1 件は外部のサイト**から確保してください (同梱 third_party_sources.json / news.json 等)。
- navi.omcha.jp (この比較サイト自身) の URL は出典にしないでください。自分の記事を自分の根拠にする循環になります。"""


def _prior_article(asin, articles_dir="data/articles"):
    """書き直しの対象なら、いまサイトに出ている記事 (ASIN ごとに最新の本文) を返す。"""
    paths = sorted(
        p for p in glob.glob(os.path.join(articles_dir, f"*-{asin}.json"))
        if not p.endswith((".enrichment.json", ".seo.json", ".quality.json"))
    )
    if not paths:
        return None
    try:
        data = _jload(paths[-1])
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _guess_brand(title):
    """新規の商品は記事が無いのでブランドが決まっていない。商品名の先頭の語から辞書を引く。

    当たらなければ None (辞書に無いブランド = tier D と見込む)。
    """
    from brand_normalizer import UNKNOWN_BRAND_LABEL, is_non_brand_raw, normalize
    import re as _re
    tokens = [t for t in _re.split(r"[\s　【】\[\]（）()／/|｜,、]+", title or "") if t]
    for tok in tokens[:3]:
        if is_non_brand_raw(tok):
            continue
        nb = normalize(tok)
        if nb.match_type != "unknown" and nb.canonical != UNKNOWN_BRAND_LABEL:
            return tok
    return None


def _score_scenarios(asin):
    """build と同じ計算で、生成前に分かる範囲の点を出す。

    戻り値は (種類, [(説明, ScoreView), ...], ブランド名)。種類は
    "prior" (書き直し: 前の記事の内容で計算) か
    "projected" (新規: 知育分野と遊びの中身が決まっていないので低い側と高い側)。
    """
    import copy
    import score_claims

    prior = _prior_article(asin)
    if prior is not None and (prior.get("product") or {}).get("brand"):
        view = score_claims.compute_view(prior)
        if view is not None:
            return "prior", [("前の記事の内容のまま", view)], prior["product"]["brand"]

    item = _amazon_item(asin)
    brand = _guess_brand(item.get("title") or "")
    base = {
        "slug": f"0000-00-00-{asin}",
        "tags": [],
        "keywords": [],
        "product": {
            "asin": asin,
            "name": item.get("title") or "",
            # 辞書に無いブランドとして計算する。名前は表示に使わない
            "brand": brand or "（辞書に無いブランド）",
            "best_price": item.get("price") or 0,
        },
    }
    low = copy.deepcopy(base)
    low["product"].update({"edu_domains": []})
    high = copy.deepcopy(base)
    high["product"].update({"edu_domains": ["STEM", "言語", "運動", "想像"]})
    out = []
    for label, art in (("知育分野を 1 つも裏取りできないとき", low),
                       ("知育 3 分野以上を裏取りできたとき", high)):
        view = score_claims.compute_view(art)
        if view is not None:
            out.append((label, view))
    return "projected", out, brand


def _score_note(asin):
    """navi-brain#165 T1: サイトに出る点数と、点の帯ごとに本文で書かない表現を渡す。

    サイトの点数は build 時に score_calculator が計算し、product.ivs_detail は表示に
    使わない。生成 AI が主観の点を前提に「安全性の高さも魅力」「自信を持って推せる」と
    書くと、表示 (例: 58 点・作り手を確かめられない) と食い違うので、生成前に build の点を渡す。
    03-invoke-jules.yml は --print-note score で同じ文面を受け取る。
    """
    import score_claims
    from score_calculator import AXES

    try:
        kind, scenarios, brand = _score_scenarios(asin)
    except SystemExit:
        return ""
    except Exception as e:  # noqa: BLE001 — 注記が作れなくても生成は止めない
        print(f"warning: score note failed, skipping: {e}", file=sys.stderr)
        return ""
    if not scenarios:
        return ""

    def fmt(v):
        a = v.axes
        return f"総合 {v.total_100} 点 / " + " / ".join(f"{label} {a[k]}" for k, _, label in AXES) + " (各 5 点満点)"

    lines = ["【この商品のサイト表示の点数 (システムが計算する。product.ivs_detail はサイトに表示されない)】"]
    if kind == "prior":
        lines.append(f"- {scenarios[0][0]}: {fmt(scenarios[0][1])}")
        lines.append("  (edu_domains を変えると点も変わる。出典で確かめられる分野だけを書く)")
    else:
        who = f"ブランド「{brand}」" if brand else "ブランドが辞書に無い前提"
        lines.append(f"- 見込み ({who}):")
        for label, v in scenarios:
            lines.append(f"  - {label}: {fmt(v)}")
    views = [v for _, v in scenarios]
    lo_maker = min(v.maker for v in views)
    lo_total = min(v.total_100 for v in views)
    hi_maker = max(v.maker for v in views)
    hi_total = max(v.total_100 for v in views)
    lines.append("- product.ivs_detail と product.ivs_score は書かない (省いてよい。サイトの表示には使わない)。本文にも点数の数字は書かない")
    lines.append("")
    lines.append("【点数の帯ごとに本文 (narrative 全体) で書かない表現 (サイトの点数と矛盾するため)】")
    lines.append("- 安全の認証 (STマーク・CE など) を出典で裏取りできない商品: "
                 f"安全性の言い切り ({score_claims.SAFETY_CLAIM_EXAMPLES} など)。"
                 "ページには認証の欄が出ない。素材・設計の事実 (「角が丸い」「水性塗料」) と"
                 "注意点は書いてよいが、安全性を高く評価する言い方にしない")
    lines.append(f"- 総合が {score_claims.LOW_TOTAL_MAX} 点以下: "
                 f"強い推奨の定型句 ({score_claims.RECOMMEND_CLAIM_EXAMPLES} など)。"
                 "closing は「どんな家庭に向くか・どんな家庭には向かないか」で締める")
    if hi_maker <= score_claims.SAFETY_CLAIM_MAX_AXIS:
        lines.append("- この商品は作り手の裏付けが見つかっていないので、認証があっても安全性の言い切りは書かない")
    elif lo_maker <= score_claims.SAFETY_CLAIM_MAX_AXIS:
        lines.append("- この商品は認証を裏取りできなければ、安全性の言い切りは書かない")
    if hi_total <= score_claims.LOW_TOTAL_MAX:
        lines.append(f"- この商品は総合が {hi_total} 点以下になる → 強い推奨の定型句は書かない")
    elif lo_total <= score_claims.LOW_TOTAL_MAX:
        lines.append(f"- この商品は条件次第で総合が {lo_total} 点まで下がる → 知育分野を裏取りできないときは強い推奨の定型句を書かない")
    return "\n".join(lines)


def _unwrap_affiliate(url):
    """楽天 (hb.afl ?pc=) / Yahoo (valuecommerce ?vc_url=) のアフィリエイト URL から商品ページを取り出す。"""
    try:
        q = parse_qs(urlparse(url or "").query)
    except ValueError:
        return ""
    for key in ("pc", "vc_url"):
        if q.get(key):
            return q[key][0]
    return url or ""


_EXCERPT_MAX_URLS = 12
_EXCERPT_TIMEOUT = 6.0
_EXCERPT_WORKERS = 6
# 書き手に渡す本文の抜き出し (navi-brain#287)。引用可の出典だけ。字数は 1 出典・1 記事の上限
_MATERIAL_PER_SOURCE = 1200
_MATERIAL_PER_ARTICLE = 3000
# 価格比較の一覧は通販の説明文の寄せ集めで、繰り返しと別の商品が混ざる。後回しにして短く取る
_MATERIAL_AGGREGATORS = ("kakaku.com", "aucfan.com")
_MATERIAL_AGGREGATOR_LIMIT = 600


def _trial_book(asin):
    """紙の絵本の試し (navi-brain#278) の本なら picture_book_trial、それ以外は None。"""
    try:
        import picture_book_trial
        return picture_book_trial if picture_book_trial.is_trial(asin) else None
    except Exception as e:  # noqa: BLE001 — 読めなければ試し無し
        print(f"warning: picture book trial unavailable: {e}", file=sys.stderr)
        return None


def _fetch_excerpts(asin, urls, fetch=None, page_blocks=None):
    """候補ページを開いて {url: (状態, 抜粋, 本文に出た語, HTTP)} を返す (navi-brain#117 段階 3)。

    Jules は閲覧ツールで本文を確かめられない候補を捨てる (不合格の型 B: 良い候補が
    あるのに非販売 0 サイトで出す)。システム側で開けたページは、商品名・型番の周りを
    短く切り出して渡す。抜粋はプロンプトにだけ入れ、repo には残さない。
    page_blocks に dict を渡すと、開けたページの段落を {url: 段落} で入れる (_materials の材料)。
    """
    import concurrent.futures as cf
    import source_pages
    fetch = fetch or source_pages.fetch_page
    try:
        item = _amazon_item(asin)
    except SystemExit:
        item = {}
    tokens = source_pages.identity_tokens(item.get("title") or "", (item.get("jan_code") or "",))
    out = {}
    book = _trial_book(asin)

    def one(u):
        page = fetch(u, timeout=_EXCERPT_TIMEOUT)
        if page.status != "ok":
            snip, hits = "", []
        elif book:
            snip, hits = book.page_excerpt(asin, page.text)
        else:
            snip, hits = source_pages.excerpt(page.text, tokens)
        # navi-brain#170 E1: 一覧に無い通販・卸の商品ページは "shop" にして、引用可にしない
        status = "shop" if page.status == "ok" and getattr(page, "shop", False) else page.status
        if page_blocks is not None and status == "ok":
            page_blocks[u] = getattr(page, "blocks", ())
        return u, (status, snip, hits, page.http)

    with cf.ThreadPoolExecutor(max_workers=_EXCERPT_WORKERS) as ex:
        for u, res in ex.map(one, list(dict.fromkeys(urls))[:_EXCERPT_MAX_URLS]):
            out[u] = res
    return out


def identifies_product(hits):
    """本文に出た語に、商品を特定できる語 (JAN・数字 3 桁以上を含む型番・辞書にあるブランド名) があるか。

    navi-brain#170 の Web を使えない書き手向けの追加の条件。strong_match は「分類語でない
    6 字以上の語」も強い一致にするが、ブランドの無い商品では「星空プロジェクター」のような
    説明の語がそれに当たり、カテゴリのランキング記事 (この商品は載っていない) が通ってしまう
    (2026-11-14 の試運転で実際に起きた)。書き手はページを開けないので、ここで絞る。

    ブランド名は、商品固有の語 (_is_distinctive_word) も一緒に出たときだけ数える
    (navi-brain#170 2026-11-18)。「タカラトミー」「トミカ」「プラレール」はサイトのナビや同じメーカーの
    別の商品のページにも出るので、ブランド名だけでは別の商品のページが通った (B09R73H4BR・
    B0HPF6J1D6: 書き手が「別の商品のページしか無い」と答えて不合格。11-18 の 14 回中 4 回)。
    """
    import brand_normalizer
    brand = False
    distinctive = False
    year = False
    for h in hits or []:
        if _is_model_number(h):
            return True
        if _is_year(h):
            year = True
            continue
        try:
            nb = brand_normalizer.normalize(h)
            # 辞書の語と完全に一致したものだけブランド名にする。部分一致 (fuzzy) は
            # 「プラレールブロック」のように辞書の語 (プラレール) を含む商品・シリーズ固有の
            # 名前なので、下の商品固有の語として見る
            is_brand = nb.tier not in ("", "D", None) and nb.match_type == "exact"
        except Exception:  # noqa: BLE001 — 辞書が読めないときは特定できたことにしない
            is_brand = False
        if is_brand:
            brand = True
        elif _is_distinctive_word(h):
            distinctive = True
    if year and _has_other_specific_word(hits):
        # 年は「別の語と一緒に出たとき」だけ型番の代わりに数える (R1)。年だけの一致は賞・
        # イベントの記事でも起きるが、「2026」「Tamagotchi」「Paradise」のように商品名の語と
        # 一緒なら、その年に出た商品のページ (B0HQYW2TFL は年を外すと正しいページ 7 件を失った)
        return True
    return brand and distinctive


def _has_other_specific_word(hits):
    """年以外に、商品名の語 (分類語・種類の語・年齢の語・辞書のブランド名でない 5 字以上。英字も可) が出たか。

    ブランド名は数えない。「2025」「タカラトミー」はメーカーの年次ニュースや賞の一覧でも並ぶ。
    """
    import brand_normalizer
    import source_pages
    for h in hits or []:
        if (not h or len(h) < 5 or _is_year(h) or h in source_pages._GENERIC_TOKENS
                or h in _NON_DISTINCTIVE_WORDS or _AGE_WORD_RE.search(h)):
            continue
        try:
            nb = brand_normalizer.normalize(h)
            if nb.tier not in ("", "D", None) and nb.match_type == "exact":
                continue
        except Exception:  # noqa: BLE001 — 辞書が読めなければ商品名の語として数える
            pass
        return True
    return False


_ASCII_WORD_RE = re.compile(r"[A-Za-z'&\-]+")
_AGE_WORD_RE = re.compile(r"歳|以上|向け|向$")
# 西暦の年 (「2025」「2024年」)。数字 3 桁以上の語は型番として商品を特定する扱いだが、年は
# 賞・イベント・記事の日付でどのページにも出る。B0FHVH6JML は抜粋 5 件とも「2025」だけの一致で
# 事前チェックを通り、書き手が「対象商品の出典が無い」と断った (navi-brain#170 R1)。
# 年だけの一致は数えず、ほかの語と一緒のときだけ数える (identifies_product)
_YEAR_RE = re.compile(r"(?:19|20)\d{2}年?")
# 5 字以上でも、商品の種類を言うだけで商品を特定しない語 (navi-brain#170 R3)。
# B0HCMM6XJN は「Pinkfong」「タブレット」の一致で、同じブランドの別の商品の投稿が通った
# キャラクター名 (ポケットモンスター等) は外さない。過去の記事で当て直すと、外して防げた不合格 1 件に対し、
# 正しい商品ページ (カワダのナノブロック等) を 2 件誤って外した
_NON_DISTINCTIVE_WORDS = {"タブレット", "スマートパッド", "プレゼント", "コレクション"}


def _is_model_number(token):
    """JAN か、数字 3 桁以上を含む型番らしい語か (西暦の年は除く)。"""
    token = token or ""
    if _is_jan(token):
        return True
    return sum(c.isdigit() for c in token) >= 3 and not _YEAR_RE.fullmatch(token)


def _is_year(token):
    return bool(_YEAR_RE.fullmatch(token or ""))


def _is_distinctive_word(token):
    """ブランド名と一緒に出たとき、商品を特定する語として数えるか (identifies_product)。

    5 字以上の和文の語で、分類語・対象年齢の語でないもの (例: ロジカルニュートン・クジラバランス)。
    英字だけの語は数えない。「(TAKARA TOMY)」のようなブランドの英字表記や「SPARK」のような
    シリーズ名が、別の商品のページにも出るため。
    """
    import source_pages
    if not token or token in source_pages._GENERIC_TOKENS:
        return False
    if _ASCII_WORD_RE.fullmatch(token) or _AGE_WORD_RE.search(token):
        return False
    if token in _NON_DISTINCTIVE_WORDS:
        return False
    return len(token) >= 5


def _is_jan(token):
    import source_pages
    return bool(source_pages._JAN_RE.fullmatch(token or ""))


def _excerpt_line(res, strict=False, asin=None):
    """候補 1 件の下に付ける 1 行。開けなかった・語が無いときもそう書く (黙って外さない)。

    strict=True (Web を使えない書き手) では、商品を特定できる語が無い一致も「参考」にする。
    """
    if res is None:
        return None
    status, snip, hits, http = res
    if status == "dead":
        return "     → リンク切れ (システムが確認)。採用しない"
    if status == "shop":
        return ("     → 通販・卸の商品ページ (システムが確認: カートのボタンと価格の表示など)。"
                "非販売の出典に数えないので採用しない")
    if status != "ok":
        return (f"     → システムからは開けなかった ({'HTTP ' + str(http) if http else '接続できず'})。"
                "閲覧ツールで開けて対象商品の話なら採用してよい")
    if not snip:
        return ("     → システムが取得した本文に商品名・型番の語が見つからなかった"
                " (通称で書かれていることもあるので、開いて確かめる)")
    import source_pages
    # 見せる語は強い順 (型番・JAN → 長い語)。「出版」のような短い語が先に並ぶと根拠が弱く見える
    shown = "」「".join(sorted(hits, key=lambda h: (not any(c.isdigit() for c in h), -len(h)))[:3])
    book = _trial_book(asin)
    if book:
        if not book.is_about_book(asin, hits):
            return (f"     参考 (本文に出たのは「{shown}」だけ。題と作者がそろわず、この本の話と確かめられないので、"
                    f"出典にしない): {snip}")
        return f"     抜粋 (システムが取得。本文に「{shown}」あり): {snip}"
    if not source_pages.strong_match(hits):
        # 分類語や語 1 つだけの一致は、別の商品のページでも起きる。採用の根拠にさせない
        return (f"     参考 (本文に出たのは「{shown}」だけ。別の商品の可能性があるので、"
                f"開いて確かめてから採用する): {snip}")
    if strict and not identifies_product(hits):
        return (f"     参考 (本文に出たのは「{shown}」だけで、型番か、ブランド名と商品固有の名前の組が無い。この商品ではなく"
                f"同じ種類の商品の一般的な話の可能性が高いので、出典にしない): {snip}")
    return f"     抜粋 (システムが取得。本文に商品名の語「{shown}」あり): {snip}"


def source_candidates(asin, no_web=False):
    """出典の候補を集める (_sources_note と navi-brain#170 の記事レーンが共有する)。

    戻り値: {"mall": [(ラベル, URL)], "third": [(URL, 題)], "prior": [URL], "dead": {URL}}。
    mall は販売ページ (価格・仕様の出典にだけ使える)、third は事前収集の第三者候補
    (最大 8 件)、prior は書き直しのとき前の記事が出典にしていた非販売のページ (最大 8 件)。
    no_web=True (Web を使えない書き手, navi-brain#170) では、omcha.jp の実使用記事も
    third の先頭に足す。書き手はページを開けないので、抜粋を取って確かめる対象にするため。
    """
    import score_per_asin_info as sc
    mall = [("Amazon 商品ページ", f"https://www.amazon.co.jp/dp/{asin}/")]
    for label, path in (("楽天", "data/raw/rakuten_matched.json"),
                        ("Yahoo!ショッピング", "data/raw/yahoo_matched.json")):
        for row in _matched(path, asin)[:1]:
            url = _unwrap_affiliate(row.get("url"))
            # 照合の誤り: 出品ページの URL に別の ASIN が埋まっている (s-b0xxxxxxxx-...)。
            # 別商品のページを「対象商品の販売ページ」として渡さない
            if url and sc.other_asin_in_url(url, asin):
                continue
            if url:
                mall.append((f"{label} 商品ページ (照合済み)", url))
    third = []  # [(url, title)]
    dead = set()
    try:
        data = _jload(f"data/raw/per_asin/{asin}/third_party_sources.json")
    except (FileNotFoundError, ValueError):
        data = {}
    for src in (data.get("sources") or []) if isinstance(data, dict) else []:
        url = src.get("url") if isinstance(src, dict) else None
        if url and sc.link_dead(src):
            dead.add(url)
            continue
        if not url or sc.is_search_result_url(url):
            continue
        # 通販サイトは非販売に数えないので候補に出さない (古い JSON に残っている分)
        if sc.host_kind(src.get("host") or urlparse(url).netloc, url) != "third_party":
            continue
        third.append((url, (src.get("title") or "").strip()))
    third = third[:8]
    news = set()
    first_party = set()
    extra = set()
    if no_web:
        try:
            posts = list(sc.first_party_posts(asin))[:3]
        except Exception as e:  # noqa: BLE001 — 読めなければ足さないだけ
            print(f"warning: first-party posts read failed: {e}", file=sys.stderr)
            posts = []
        listed_third = {u for u, _ in third}
        # ASIN で紐づいた実使用記事は、事前収集 (third) に同じ URL があっても珍しい語を求めない
        first_party.update(u for u in posts if u not in dead)
        third = [(u, "おもちゃいろ (omcha.jp) の実使用記事") for u in posts
                 if u not in listed_third and u not in dead] + third
        # 候補供給 P1a: Google ニュースの転送 URL を 01-fetch-products が元記事に解いた分
        # (data/raw/news_resolved.json)。書き手はページを開けないので、元記事の URL を抜粋の
        # 対象にする。ニュース検索は商品名の語で引くため、同じブランド・シリーズの別の商品の
        # 記事が混ざる (citable_urls が「商品に固有の珍しい語」を求める。下の rare_tokens)
        listed_third = {u for u, _ in third} | dead
        for u, t in _resolved_news(asin)[:_NEWS_MAX]:
            if u not in listed_third:
                third.append((u, ("ニュース: " + t) if t else "ニュース"))
                news.add(u)
                listed_third.add(u)
        # 記事レーンが別の検索で見つけ、事前チェックを通った URL (extra_source_search)。抜粋を
        # 取る数の上限で切られないよう先頭に置く。環境変数が無ければ空 (今までどおり)
        import extra_source_search
        # 前の記事の出典と同じページは、前の記事の側に残す (extra には型番の条件が付き、出典の記録からも外れる)
        listed_keys = {_page_key(u) for u in [*listed_third, *sc.prior_article_urls(asin)]}
        found = [(u, t) for u, t in extra_source_search.saved_sources(asin)
                 if _page_key(u) not in listed_keys and sc.host_kind(urlparse(u).netloc, u) == "third_party"]
        extra.update(u for u, _ in found)
        third = found + third
    # navi-brain#92: 書き直しでは、前の記事が見つけた非販売の出典も材料になる。
    # 前の記事は「本文から参照していない」だけで非販売を 2 サイト以上持っていることが多い
    listed = {_page_key(u) for u in [*(u for u, _ in third), *dead]}  # リンク切れは前の記事の出典としても出さない
    prior = [u for u in sc.prior_article_urls(asin) if _page_key(u) not in listed][:8]
    return {"mall": mall, "third": third, "prior": prior, "dead": dead, "news": news,
            "first_party": first_party, "extra": extra, "asin": asin}


_NEWS_MAX = 3  # ニュースの候補は 1 商品 3 件まで (抜粋の取得は合計 _EXCERPT_MAX_URLS 件で切る)
_RARE_MAX_DF = 3  # カタログの商品名のうち、この件数以下にしか出ない語を「商品に固有」とみなす


def _resolved_news(asin):
    """per_asin の news.json のうち、元記事の URL に解けたもの [(URL, 題)]。"""
    import score_per_asin_info as sc
    try:
        cache = _jload("data/raw/news_resolved.json")
        news = _jload(f"data/raw/per_asin/{asin}/news.json")
    except (FileNotFoundError, ValueError):
        return []
    urls = (cache.get("urls") or {}) if isinstance(cache, dict) else {}
    items = (news.get("items") or []) if isinstance(news, dict) else []
    out = []
    for it in items:
        if not isinstance(it, dict):
            continue
        e = urls.get(it.get("url") or "")
        u = e.get("url") if isinstance(e, dict) and e.get("status") == "ok" else None
        if not u or sc.is_search_result_url(u):
            continue
        if sc.host_kind(urlparse(u).netloc, u) != "third_party":
            continue
        out.append((u, (it.get("title") or "").strip()))
    return list(dict.fromkeys(out))


_catalog_df_cache = None  # (作業ディレクトリ, Counter)


def _catalog_token_df():
    """per_asin の全商品名で、識別語 (source_pages.identity_tokens) ごとに出る商品の数。

    1 プロセスで 1 回だけ数える (約 2 万件で数秒)。作業ディレクトリが変わったら数え直す。
    """
    global _catalog_df_cache
    cwd = os.getcwd()
    if _catalog_df_cache is None or _catalog_df_cache[0] != cwd:
        import collections
        import source_pages
        df = collections.Counter()
        for p in glob.glob("data/raw/per_asin/*/amazon.json"):
            try:
                d = _jload(p)
            except (OSError, ValueError):
                continue
            item = d.get("item") if isinstance(d, dict) else None
            title = (item or {}).get("title") if isinstance(item, dict) else None
            if title:
                df.update(set(source_pages.identity_tokens(title, ())))
        _catalog_df_cache = (cwd, df)
    return _catalog_df_cache[1]


def rare_tokens(asin):
    """この商品の識別語のうち、カタログの商品名にほとんど出ない語 (_RARE_MAX_DF 件以下)。

    ニュースの候補の追加の条件 (候補供給 P1a)。ブランド名・シリーズ名・キャラクター名は
    多くの商品名に出るので外れ、型番・商品固有の名前が残る。2026-11-23 の試し (38 商品) では、
    今の条件だけだと要るサイト数に届いた 13 件のうち約 6 件が別の商品の記事で、この条件を足すと
    9 件・うち本物が 6〜7 件になった。
    """
    import source_pages
    if not asin:
        return set()
    try:
        item = _amazon_item(asin)
    except (SystemExit, OSError, ValueError):
        return set()
    toks = source_pages.identity_tokens(item.get("title") or "", (item.get("jan_code") or "",))
    df = _catalog_token_df()
    return {t for t in toks if t not in source_pages._GENERIC_TOKENS and df.get(t, 0) <= _RARE_MAX_DF}


def _rare_word_hit(asin, hits):
    rare = rare_tokens(asin)
    return any(h in rare for h in hits or [])


def _strong(hits):
    import source_pages
    return source_pages.strong_match(hits)


def _needs_rare_word(candidates, url):
    """この候補に「商品に固有の珍しい語」を求めるか。omcha.jp の実使用記事 (ASIN で紐づけ済み) 以外の全部。

    最初はニュースの候補だけに求めた (P1a)。同じ測り方で Tavily の事前収集・前の記事の出典を見ると、
    今の条件 (strong_match + identifies_product) を通った 39 件のうち 10 件は珍しい語が無く、10 件とも
    タグ・カテゴリの一覧、メーカーのトップ、別の商品のページ、2012 年の別の記事だった (2026-11-23)。
    「仮面ライダーマイス」「マンハッタントーイ」のようなシリーズ名・ブランド名が 5 字以上の
    商品固有の語として数えられ、ブランド名と組で identifies_product を通っていた。
    """
    return url not in (candidates.get("first_party") or ())


def _lacks_model_number(candidates, url, hits):
    """別の検索で見つけた候補 (extra) で、商品名に型番があるのに本文に型番も JAN も無いか。

    検索し直して見つかるページは、同じシリーズの別の商品やブランドの商品一覧が多い。商品名の語は
    そこにも出るので、型番のある商品は型番か JAN が本文にあるページだけにする。事前収集の候補・
    前の記事の出典には求めない (今までの合否を変えない)。
    """
    if url not in (candidates.get("extra") or ()):
        return False
    import source_pages
    try:
        title = _amazon_item(candidates.get("asin")).get("title") or ""
    except (SystemExit, OSError, ValueError):
        return False
    return (any(_is_model_number(t) for t in source_pages.identity_tokens(title))
            and not any(_is_model_number(h) for h in hits or []))


def _compat_models(title):
    """商品名の型番のうち、対応する機種として書かれたもの (「EK7000/Braveシリーズ対応」「対応 insta360」)。

    取り付け具・ケースなどの商品名には相手の機種の型番が並ぶ。自分の型番として数えると、
    相手の機種を紹介するページが、この商品のページとして通る (B0FQJCT4F2: 吸盤マウントにカメラの記事)。
    """
    import source_pages
    out = set()
    for t in source_pages.identity_tokens(title or ""):
        if not _is_model_number(t) or _is_jan(t):
            continue
        x = r"(?<![A-Za-z0-9])" + re.escape(t) + r"(?![A-Za-z0-9])"
        if (re.search(x + r"[^\s()（）\[\]【】]{0,15}(?:対応|専用|互換)", title)
                or re.search(r"(?<!\S)(?:対応|互換)(?:機種)?[\s:：]*" + x, title)):
            out.add(t)
    return out


def _coincidental_match(candidates, url, hits, snip=""):
    """本文に出た語が、この商品を指すと言えないか。

    - 対応する機種の型番 (_compat_models) を除くと、商品を特定できる語が残らない
    - 出た語が型番 1 つだけ (JAN は除く) で、抜粋 (snip) にも URL にも商品名の語が無い。短い型番は
      無関係な番号と重なる (B0C93F9B9M: シャボン玉の PS052 に海外のシール材の部品表、
      B0D7P9VFQJ: ナーフの F8635 に飛行機の便名)
    """
    import source_pages
    if not _needs_rare_word(candidates, url):
        return False
    asin = candidates.get("asin")
    if not asin or _trial_book(asin):
        return False
    try:
        title = _amazon_item(asin).get("title") or ""
    except (SystemExit, OSError, ValueError):
        return False
    own = [h for h in hits or [] if h not in _compat_models(title)]
    if len(own) < len(hits or []) and not (
            source_pages.strong_match(own) and identifies_product(own) and _rare_word_hit(asin, own)):
        return True
    specific = [h for h in own if h not in source_pages._GENERIC_TOKENS]
    # 「77842」「077842」は同じ型番の 2 通りの書き方
    if (not specific or not all(_is_model_number(h) and not _is_jan(h) for h in specific)
            or len({re.sub(r"\D", "", h).lstrip("0") for h in specific}) > 1):
        return False
    around = f"{snip} {url}".lower()
    common = {w.lower() for w in source_pages._GENERIC_TOKENS | source_pages._STOP_TOKENS}
    words = {w.lower() for w in source_pages._WORD_RE.findall(title)} - common
    return not any(w in around for w in words)


def _page_key(url):
    """同じページかを見分ける鍵。http と https・末尾の / の違いは同じページとみなす。"""
    return re.sub(r"^https?://", "", url or "").rstrip("/")


def _is_japanese(text):
    """日本語の文章か (かなが 5% 以上。型番・寸法・漢字の多い仕様の文も日本語に数える)。"""
    return len(re.findall(r"[ぁ-ゖァ-ヺー]", text or "")) * 20 >= len(text or "") > 0


def excerpt_targets(candidates):
    """抜粋を取りに行く URL (候補の順。_fetch_excerpts が先頭 _EXCERPT_MAX_URLS 件で切る)。"""
    return list(dict.fromkeys([u for u, _ in candidates["third"]] + list(candidates["prior"])))


def citable_urls(candidates, excerpts):
    """Web を使えない書き手が sources の非販売に使ってよい URL (navi-brain#170)。

    システムが開けて (status ok)、抜粋があり、本文の語の一致が強く (source_pages.strong_match)、
    商品を特定できる語が出た (identifies_product) 候補だけ。「参考」(一致が弱い)・開けなかった・リンク切れは、書き手が自分で確かめられない
    ので使わせない。順序は候補の順。
    """
    import source_pages
    import source_sites
    out = []
    book = _trial_book(candidates.get("asin"))
    for url in excerpt_targets(candidates):
        res = (excerpts or {}).get(url)
        if not res:
            continue
        host = source_sites.host_of(url)
        # 事前収集に販売ページが混ざることがある (amazon.jp の欲しいものリスト等)。amazon.jp は
        # quality_gate の販売判定 (amazon.co.jp の部分一致) に掛からず非販売のサイトに数えられるので、
        # ここで外す (販売ページは非販売の出典にならない)
        if not host or source_sites.is_retail(host) or source_sites.registered_domain(host).split(".")[0] == "amazon":
            continue
        status, snip, hits = res[0], res[1], res[2]
        if book:
            if status == "ok" and snip and book.is_about_book(candidates["asin"], hits):
                out.append(url)
            continue
        if status == "ok" and snip and source_pages.strong_match(hits) and identifies_product(hits):
            if _needs_rare_word(candidates, url) and not _rare_word_hit(candidates.get("asin"), hits):
                continue
            if _lacks_model_number(candidates, url, hits) or _coincidental_match(candidates, url, hits, snip):
                continue
            out.append(url)
    return out


def _material_anchors(hits, rare, all_hits=()):
    """本文の抜き出しの起点にする語: 型番と、固有の名前のうちカタログでいちばん珍しいもの。

    シリーズ名 (インセクトワールド) は同じシリーズの別の商品のページにも出るので、
    商品の名前 (キングビートル) があるときはそちらを起点にする。
    """
    # 「2in1」「Step1」のような仕様の語は型番にしない (カタログで珍しい語か JAN だけ)
    codes = [h for h in hits if not _is_year(h) and any(c.isdigit() for c in h) and (h in rare or _is_jan(h))]
    words = [h for h in hits if h in rare and h not in codes]
    if words:
        df = _catalog_token_df()
        # ほかの出典に出た語も含めて比べる (シリーズ名しか無いページは、別の商品のページのことがある)
        least = min(df.get(h, 0) for h in [*words, *(h for h in all_hits if h in rare and h not in codes)])
        words = [h for h in words if df.get(h, 0) == least]
    return codes + words


def _materials(candidates, excerpts, page_blocks):
    """引用可の出典ごとの本文の抜き出し {url: 文}。取れない出典は入らない (短い抜粋のまま)。

    引用可かどうかの判定 (citable_urls) は短い抜粋のときと同じで、ここは量だけを足す。
    紙の絵本 (試し) は対象外。
    """
    import source_pages
    asin = candidates.get("asin")
    if not page_blocks or _trial_book(asin):
        return {}
    rare = rare_tokens(asin)
    out, seen, left = {}, set(), _MATERIAL_PER_ARTICLE
    citable = citable_urls(candidates, excerpts)
    all_hits = [h for url in citable for h in excerpts[url][2]]
    try:
        title = _amazon_item(asin).get("title") or ""
    except (SystemExit, OSError, ValueError):
        title = ""
    model_tokens = source_pages.identity_tokens(title)  # 別の型番を見分ける (本文に自分の型番が無いページもある)

    def aggregator(url):
        host = urlparse(url).netloc.lower()
        return any(host == a or host.endswith("." + a) for a in _MATERIAL_AGGREGATORS)

    for url in sorted(citable, key=aggregator):  # 安定ソート: 候補の順のまま、一覧だけ後ろ
        hits = excerpts[url][2]
        cap = _MATERIAL_AGGREGATOR_LIMIT if aggregator(url) else _MATERIAL_PER_SOURCE
        used = set(seen)  # 採らなかった出典の文は、後の出典で使えるようにしておく
        text = source_pages.material(page_blocks.get(url), [*model_tokens, *hits],
                                     _material_anchors(hits, rare, all_hits), min(cap, left), used)
        # 外国語のページは、出典には使えるが長い本文は渡さない (短い抜粋のまま)。書き手が訳して
        # 使うと誤りに気付きにくく、相場の予想のような記事に要らない話も多い
        if not _is_japanese(text):
            continue
        # 短い抜粋より少ないなら足しにならない
        if len(text) <= len(excerpts[url][1]):
            continue
        out[url] = text
        seen = used
        left -= len(text)
    return out


def _sources_note(asin, fetch_excerpts=False, fetch=None, no_web=False, excerpts=None, page_blocks=None):
    """sources_v5 を満たす組み立て方の注記 (#9239 → navi-brain#92 案 C)。

    gate の条件は「本文 (claims / review_signals) の supporting_source_ids から参照された
    非販売の出典が、別々のサイトで 2 件以上」。合計件数の条件は無い。使ってよい URL を
    具体的に並べ、数え方 (サイト単位・SNS は 1・通販は数えない) を渡す。
    03-invoke-jules.yml は --print-note sources --fetch-excerpts で同じ文面を受け取る。

    fetch_excerpts=True のとき (navi-brain#117 段階 3) は候補と前の記事の出典を開き、
    抜粋を付ける。抜粋のある候補は、Jules が閲覧で開けなくても採用してよいと伝える。
    リンク切れと記録された候補 (score_per_asin_info.link_dead) は並べない。

    no_web=True (navi-brain#170: Web を使えない書き手) では、非販売の出典を「抜粋」付きの
    候補からだけ選ばせる文面にする。excerpts を渡されたら取得し直さずにそれを使う
    (記事レーンが出典の事前確認で取得した結果を使い回す)。page_blocks はそのとき集めた段落で、
    引用可の出典には短い抜粋の代わりに本文の抜き出しを付ける (_materials)。
    """
    cand = source_candidates(asin, no_web=no_web)
    mall = [f"- {label}: {url}" for label, url in cand["mall"]]
    third, prior = cand["third"], cand["prior"]
    if excerpts is None:
        excerpts = {}
        page_blocks = {}
        if (fetch_excerpts or no_web) and (third or prior):
            try:
                excerpts = _fetch_excerpts(asin, excerpt_targets(cand), fetch=fetch, page_blocks=page_blocks)
            except Exception as e:  # noqa: BLE001 — 抜粋は補助。取れなくても注記は出す
                print(f"warning: excerpt fetch failed, listing URLs only: {e}", file=sys.stderr)

    materials = _materials(cand, excerpts, page_blocks) if no_web and excerpts else {}

    def lines(url, title=""):
        out = [f"   - {url}" + (f" ({title[:60]})" if title else "")]
        extra = _excerpt_line(excerpts.get(url), strict=no_web, asin=asin) if excerpts else None
        res = excerpts.get(url) if excerpts else None
        if (no_web and extra and not _trial_book(asin) and _needs_rare_word(cand, url) and res and res[0] == "ok" and res[1]
                and _strong(res[2]) and identifies_product(res[2])
                and (not _rare_word_hit(asin, res[2]) or _lacks_model_number(cand, url, res[2])
                     or _coincidental_match(cand, url, res[2], res[1]))):
            # citable_urls と同じ判定。本文に商品に固有の語が無いもの
            extra = ("     参考 (本文にこの商品に固有の名前・型番が無いか、番号の一致だけ。同じブランド・シリーズの別の商品や"
                     f"一覧・無関係なページの可能性が高いので、出典にしない): {res[1]}")
        if url in materials and extra and extra.lstrip().startswith("抜粋"):
            extra = extra[: -len(res[1])] + materials[url]
        if extra:
            out.append(extra)
        return out

    required = required_non_sales_sites(asin)
    new_note = ("※この商品は新発売のため、業務規定・テンプレート・本プロンプトで「非販売の出典 2 サイト (2 件以上)」とある箇所は、"
                "すべて「1 サイト (1 件以上)」と読み替えてください。"
                "発売まもない商品で第三者のレビューが少ないため、非販売の出典は 1 サイト (メーカー公式でも可) で足ります。"
                "口コミ (review_signals) は、出典に実際にある第三者の声だけ書いてください。"
                "無ければ review_signals は空でよく、口コミがまだ少ないことは product.cons に 1 回だけ書いてください (narrative には書かない)。"
                "出典に無い口コミは作らないでください。書いた要素の supporting_source_ids は実在する非販売の出典を指してください。") if required == 1 else ""
    if no_web:
        first = ("1. 非販売 (第三者) の出典は、下の候補のうち「抜粋」が付いたもの (システムが本文を"
                 "取得して商品名・型番の語を確かめたもの) からだけ選ぶ。あなたは Web 検索・URL 閲覧を"
                 "使えない。「参考」「システムからは開けなかった」「リンク切れ」「語が見つからなかった」の"
                 "候補と、このプロンプトに無い URL は sources に載せない (載っていたら記事は公開されない)。")
    else:
        first = (f"1. 非販売 (第三者) の出典を、別々のサイトから {required} 件以上確保する。まず下の候補を"
                 "閲覧ツールで開き、対象商品について書かれているものを採用する。足りなければ検索で探す。")
    blocks = [
        "【sources の組み立て (品質ゲート sources_v5: 本文から参照された非販売の出典が、"
        f"別々のサイトで {required} 件以上)】",
        first,
    ]
    if new_note:
        blocks.append(new_note)
    if excerpts and no_web:
        blocks.append(
            "   **「抜粋」が付いた候補は、システムが本文を取得して商品名・型番の語を確かめたもの。**"
            "notes と本文は抜粋に書かれている範囲で書き、抜粋に無いことは書かない。同じブランドの"
            "別の商品の話なら採用しない。")
        if materials:
            blocks.append("   長い抜粋はページの段落をそのまま並べたもの。この商品の話だけを使い、混ざった別の商品の話や"
                           "サイトの案内は使わない。文をそのまま写さない。")
    elif excerpts:
        blocks.append(
            "   **「抜粋」が付いた候補は、システムが本文を取得して商品名・型番の語を確かめたもの。**"
            "閲覧ツールで開けない・本文が読めないときも、抜粋を読んで対象商品についての記述だと"
            "判断できれば採用してよい (「確認できなかった」として捨てない)。その場合 notes と本文は"
            "抜粋に書かれている範囲で書き、抜粋に無いことは書かない。同じブランドの別の商品の"
            "話なら採用しない。「参考」の候補は一致が弱いので、開いて確かめられたときだけ採用する。")
    if third:
        blocks.append("   第三者の候補 (システムが事前収集。商品が違う・読めないものは採用しない):")
        for u, t in third:
            blocks.extend(lines(u, t))
    if prior:
        if excerpts:
            blocks.append("   前の記事が出典にしていた非販売のページ (書き直しでは、抜粋で対象商品と"
                          "確かめられたものは原則として残し、claims / review_signals から参照する):")
        else:
            blocks.append("   前の記事が出典にしていた非販売のページ (同じく開いて確認してから採用する):")
        for u in prior:
            blocks.extend(lines(u))
    blocks.extend([
        "2. 採用した出典は、それが裏付けた claims / review_signals の supporting_source_ids に"
        "必ず id を書く。**どこからも参照されない出典は数えられない**ので、参照しない出典は載せない。",
        "3. 数え方: サイトはドメイン単位 (ja.wikipedia.org と en.wikipedia.org、"
        "toy.example.co.jp と example.co.jp は 1 サイト)。SNS (YouTube・X・Instagram・TikTok 等) は"
        "合わせて 1 サイトまで。販売ページ・通販サイト (ヨドバシ・ビックカメラ等) は非販売に数えない。"
        "omcha.jp の記事は 1 サイトなので、もう 1 サイトは外部が要る。"
        "news.json の Google ニュースの URL (news.google.com) と Google Books は、媒体が違っても"
        "google.com の 1 サイトになる。ニュースを 2 件目に数えたいときは、記事を開いて配信元の URL を載せる。",
        "4. 価格・仕様の主張には販売ページを出典にしてよい (非販売の 2 サイトの代わりにはならない)。"
        "使ってよい販売ページ:",
    ])
    blocks.extend("   " + m for m in mall)
    if no_web:
        blocks.append(
            "5. 保存する前に、参照された非販売の出典のサイト数を数える。足りなくても、抜粋の付いて"
            "いない URL・架空の URL・別の商品のページで埋めない。")
    else:
        blocks.append(
            f"5. 保存する前に、参照された非販売の出典のサイト数を数える。{required} 未満なら 1 に戻って足す。"
            "件数を埋めるための出典・架空の URL・別の商品のページは引き続き禁止。")
    return "\n".join(blocks)


def _amazon_item(asin):
    raw = _jload("data/raw/amazon.json")
    for item in raw.get("items", []):
        if isinstance(item, dict) and item.get("asin") == asin:
            return item
    # 楽天ランキング由来の新規 ASIN (#810 Phase 1.5)
    per = f"data/raw/per_asin/{asin}/amazon.json"
    if os.path.exists(per):
        d = _jload(per)
        item = d.get("item") or d
        if isinstance(item, dict):
            return item
    raise SystemExit(f"ASIN {asin}: amazon.json にも per_asin にも商品データが無い")


def _matched(path, asin):
    """照合済みの楽天/Yahoo の出品のうち、対象 ASIN のもの。

    中古等・消えた出品 (market_prices.is_unusable) は渡さない。表示側は使わないが、
    書き手に渡すと本文に「楽天は中古品で 7,480 円」のような価格が残る (#12578 の続き)。
    別の商品と分かった出品と、商品名だけの照合で題名の見比べ (listing_review.py) がまだの出品も
    同じ理由で渡さない。
    """
    import market_prices
    try:
        return [i for i in _jload(path).get("items", [])
                if i.get("matched_asin") == asin and not market_prices.is_unusable(i)
                and not market_prices.is_rejected_listing(asin, i.get("url") or "")
                and not market_prices.is_unreviewed_text_match(i)]
    except FileNotFoundError:
        return []


_SOURCES_RULES_REPOLESS_HEAD = "【sources のルール (リポジトリ非接続環境向けの明確化・必読)】"
_SOURCES_RULES_END = "【品質ゲートで機械検査される項目】"
# navi-brain#170: Web を使えない書き手 (K8 の記事レーン・agy の道具は read_file だけ) 向けの差し替え。
# 非接続用の段落は「まず検索・URL 閲覧で裏取りを」と指示しているので、そのまま渡すと
# 書き手は使えない道具を探し、プロンプトに無い URL を足しうる (11-14 の試験で 404 / 403 の URL が入った)。
_SOURCES_RULES_NO_WEB = """【sources のルール (Web を使えない書き手向け・必読)】
- あなたは Web 検索・URL 閲覧を使えません。出典の選び方と必要なサイト数は、上の【sources の組み立て】が正です。
- 同梱の per_asin の news.json / books.json / youtube.json の URL は、記事の news / books / youtube_embeds 欄にだけ使ってよい。sources には載せない。

"""


def _swap_sources_rules_for_no_web(prompt):
    """非接続用の【sources のルール】段落を Web 無し用に置き換える (見つからなければ例外)。"""
    a = prompt.index(_SOURCES_RULES_REPOLESS_HEAD)
    b = prompt.index(_SOURCES_RULES_END, a)
    return prompt[:a] + _SOURCES_RULES_NO_WEB + prompt[b:]


def _series_note(asin, articles_dir="data/articles"):
    """同じシリーズの型違い (本サイトで公開中) を how_to_choose で書き分けさせる注記 (navi-brain#211 L3)。

    型違いが無い・判定できないときは空文字 (プロンプトは従来どおり)。
    """
    try:
        import series_rewrite
        return series_rewrite.prompt_note(asin, articles_dir)
    except Exception as e:  # best-effort: 注記が作れなくてもプロンプトは出す
        print(f"warning: series note failed: {e}", file=sys.stderr)
        return ""


def _age_note(asin, path=None):
    """data/age_overrides.json にメーカー公式で確かめた対象年齢があれば、それに合わせさせる注記。

    ページの表示は override で上書きされるが、本文・FAQ は書き手の文のまま残る
    (2026-12-06: 表示は 3 歳以上なのに本文が「0歳から」の記事があった)。無ければ空文字。
    """
    try:
        from pathlib import Path

        import age_semantics
        p = Path(path) if path else age_semantics.AGE_OVERRIDES_PATH
        entry = (json.loads(p.read_text(encoding="utf-8")).get("overrides") or {}).get(asin)
        months = entry.get("age_min_months") if isinstance(entry, dict) else None
        if not isinstance(months, int) or not entry.get("source"):
            return ""
        label = age_semantics.months_label(months)
        checked = ("メーカー公式で確認済み" if age_semantics.age_source_label(entry["source"]) == "メーカー公表"
                   else "販売ページの表示で確認。メーカー公表とは書かない")
    except Exception as e:  # best-effort: 注記が作れなくてもプロンプトは出す
        print(f"warning: age note failed: {e}", file=sys.stderr)
        return ""
    quote = entry.get("quote") or ""
    return (
        f"【対象年齢 ({checked}・最優先)】\n"
        f"- この商品の対象年齢は **{label}** (出典: {entry['source']} 「{quote}」)。\n"
        f"- product.target_age は「{label}」にする。本文・FAQ・おすすめの年齢もこれより低く書かない"
        " (低く書くと誤飲の危険がある物を小さい子向けに勧めてしまう)。"
        "口コミや他サイトに低い年齢があっても採らない。"
    )


def _verdict_note(asin, articles_dir="data/articles"):
    """書き直しのとき、公開中の判定 (verdict.headline) をそのまま使わせる注記。新記事は空文字。

    判定を 1 つに言い切る書き方 (テンプレート §5.E) は新記事だけに効かせる。書き直しは同じ商品の
    公開中の記事を置き換えるので、渡さないと公開中の判定まで変わる (2026-12-24)。
    """
    try:
        import rewrite_queue
        slug = rewrite_queue.newest_body_slug(asin, articles_dir)
        if not slug:
            return ""
        headline = (_jload(os.path.join(articles_dir, f"{slug}.json")).get("verdict") or {}).get("headline")
    except Exception as e:  # best-effort: 注記が作れなくてもプロンプトは出す
        print(f"warning: verdict note failed: {e}", file=sys.stderr)
        return ""
    if not isinstance(headline, str) or not headline.strip():
        return ""
    return (
        "【公開中の判定 (verdict.headline はこの文をそのまま使う・テンプレート §5.E より優先)】\n"
        f"- {headline.strip()}\n"
        "- この記事は書き直しで、公開中の判定は変えない。言い切りの形に直さない。"
        "変えてよいのは、25〜50 字に収まらない・金額や在庫が入っている・確かめた事実と違うときだけで、"
        "そのときも判定の向き (薦める・薦めない・誰に合うか) は保つ"
    )


PICTURE_BOOK_TYPE = "picture_book"


def _paper_book_note(asin):
    """紙の絵本 (navi-brain#278 の試し) の書き分けの注記。一覧の本でなければ空文字。"""
    if not _trial_book(asin):
        return ""
    return (
        "【紙の絵本の書き方】\n"
        "- この商品はおもちゃではなく紙の絵本。読む人は、わが子に合うか・贈って喜ばれるかを知りたい親や贈る人。"
        "**同梱の材料 (amazon.json の title / features・出典) にあることだけ**を書き、無いことは推測で埋めない。\n"
        "- いちばん先に答えること: 何歳ごろに合うか、読み聞かせでどこが楽しいか。"
        "声の出し方・ページをめくる間・子どもの反応など、読む場面が目に浮かぶように書く\n"
        "- 贈り物の目線: 出産祝い・誕生日で選ばれる理由、判型 (ボードブックか・大きさ・ページ数)、"
        "長く読み継がれている本か (初版の年や発行部数は出典にあるときだけ)\n"
        "- 選び分け (how_to_choose・closing・faq): 比べる相手は**出典に題が出ている絵本だけ** (同じ作者・同じシリーズ・"
        "版違い・同じ年ごろの絵本)。出典に無ければ、年齢・長さ・判型・話の運びなどの選び方の軸で書く。"
        "出典に題がある絵本に限り、「competitors.json に無い商品名は禁止」「competitors が空なら商品名を出さない」より**この行を優先する** (価格と ASIN は書かない)。**おもちゃ・ベビー用品・キャラクターグッズとは比べない・勧めない**\n"
        "- **本文の文章をそのまま引用しない**。筋は触りだけにし、結末やしかけの答えを明かさない\n"
        "- 電池・部品・対象年齢の安全基準など、おもちゃの項目は書かない。「知育玩具」「おもちゃ」と呼ばず「絵本」と書く。"
        "tags に「絵本」を入れる"
    )


def _picture_book_note(amazon_item):
    """境界の知育絵本 (布絵本・しかけ・音の出る絵本。#3311 段階 2) の書き分けの注記。

    種類の判定は toy_type.py (data/toy_types.yaml の picture_book)。新しい記事には
    タグが無いので、カテゴリ名と Amazon の商品名で判定する。当たらなければ空文字。
    """
    try:
        import toy_type
        item = amazon_item if isinstance(amazon_item, dict) else {}
        types, _ = toy_type.classify(toy_type.browse_node_names(item), [], str(item.get("title") or ""))
    except Exception as e:  # best-effort: 注記が作れなくてもプロンプトは出す
        print(f"warning: picture book note failed: {e}", file=sys.stderr)
        return ""
    if PICTURE_BOOK_TYPE not in types:
        return ""
    return (
        "【絵本の形をしたおもちゃの書き分け (布絵本・しかけ絵本・音の出る絵本など)】\n"
        "- この商品は本の形をした知育玩具。おもちゃとしての評価に加えて、次の点を書く。"
        "**同梱の材料 (amazon.json の title / features・出典) にあることだけ**を書き、無いことは推測で埋めない (書かずに済ませる)。\n"
        "- 読み聞かせ・遊び方: 対象の月齢・年齢で、大人がどう一緒に使うか (見せる・触らせる・めくる・指さして言葉をかける など)。"
        "narrative の遊び方と FAQ に入れる\n"
        "- 中身: ページ数、しかけの種類 (めくる・引っぱる・鏡・カシャカシャ・音など)\n"
        "- 手入れ: 素材と洗えるか (手洗いか洗濯機か)。音の出るものは電池の種類と音量の調整\n"
        "- 物語の本として作者や文学的な価値を論じない (この記事はおもちゃの比較記事)。"
        "紙の絵本の名作と比べる・勧めることもしない"
    )


PHOTOS_MARK = "【商品写真】"


def _photos_note(photos):
    """書き手に商品写真を直接見せるときの注記 (navi-brain#287)。photos は渡す枚数。0 なら空文字。"""
    if not photos:
        return ""
    return f"""{PHOTOS_MARK} 商品ページに載っている写真 {photos} 枚 (ファイルの場所は呼び出しの指示にある)
- 書き始める前に全部開いて見る。写真で見えることは商品データと同じ材料で、「抜粋に無いことは書かない」の例外として書いてよい。
- 拾うもの: 子どもがどの部品をどう使っているか・部品の形と色・同梱品・印刷された説明。文字の材料に無い**この商品だけのしかけ**が見つかったら、`why_this_product` か `daily_use` で具体的に書く。
- **写っていることだけを書く。** 写っていない動き・音・手ざわり・手順、子どもの気持ちを補わない。はっきり見えないもの・写真どうしで違うものは書かない。
- **数・色・開閉などの状態は、書く前に写真で確かめ直す。** 部品ごとに別々に数える (ピースの色数を、かぎの色数として書かない)。
- 小物・背景・別売りかもしれない物を同梱品と書かない。写っていない付属品 (収納トレー・袋など) を足さない。写っている人の見た目に触れない。印刷された効果の宣伝 (「脳の発達を促す」など) は写さない。
- 「写真では」のように写真の説明をしない。写真で見つけた部品の注意点は、記事全体で 1 回だけ書く。
- 写真の事実を `claims` に入れるときは、Amazon の商品ページを出典にする (非販売の出典には数えない)。認証マークは §6.4.2 に従い、写真だけでは申告しない。"""


def _agents_sections(text, numbers):
    """AGENTS.md から「## N.」の節だけを抜き出す。見出しが見つからなければ全文を返す。"""
    out = []
    for n in numbers:
        m = re.search(rf"(?ms)^## {re.escape(n)}\. .*?(?=^## |\Z)", text)
        if not m:
            print(f"warning: AGENTS.md section {n} not found, using full text", file=sys.stderr)
            return text
        out.append(m.group(0).strip())
    return "\n\n".join(out)


_OUTPUT_RULES_REPOLESS = """このセッションはリポジトリ非接続 (repoless) です。必要な入力データは本プロンプト末尾に全て同梱しています。

【最重要・成果物ルール (リポジトリ規定の置き換え)】
- 後述の「業務規定 (AGENTS.md)」の §1 リポジトリ保護ルール・§2 入力データ・§5 提出フローは、リポジトリ非接続のため以下で置き換えます:
  - 成果物はワークスペース直下に data/articles/{today}-{asin}.json の 1 ファイルのみ作成する
  - git 操作・PR 作成・ブランチ作成・検証スクリプト実行は不要 (システム側で実施する)
  - 入力データはファイルシステムではなく本プロンプト同梱の「入力データ」セクションを使う
- 一時ファイルを作った場合は完了前に必ず削除し、最終的なファイル追加が上記 1 ファイルだけになるようにすること"""
_OUTPUT_RULES_NO_WEB = """必要な入力データは本プロンプト末尾に全て同梱しています。

【成果物】
- 記事 JSON 1 つを、応答の ```json ブロック 1 個で出す。ファイル作成・git 操作・検証スクリプトの実行はしない (システム側で行う)"""


def build_prompt(asin, today=None, no_web=False, excerpts=None, fetch=None, page_blocks=None, photos=0):
    """自己完結のプロンプトを返す。

    no_web=True は navi-brain#170 の記事レーン用: 出典の注記を抜粋付き・Web 無しの文面にし、
    【sources のルール】段落を差し替える。excerpts は事前確認で取得した抜粋 (渡さなければ取得する)。
    no_web=False の出力は従来と同じ。
    no_web では、書き手に実行できない規定 (リポジトリ操作・CI・提出フロー) と重複するデータを
    渡さない (navi-brain#287)。photos は書き手に直接見せる商品写真の枚数。
    """
    today = today or datetime.now(JST).strftime("%Y-%m-%d")
    today_iso = f"{today}T10:00:00+09:00"

    amazon_item = _amazon_item(asin)
    rakuten = _matched("data/raw/rakuten_matched.json", asin)
    yahoo = _matched("data/raw/yahoo_matched.json", asin)
    per_asin = {}
    for p in sorted(glob.glob(f"data/raw/per_asin/{asin}/*.json")):
        base = os.path.basename(p)
        if base.endswith(".raw.json") or base == VOICES_MATERIAL:
            # 購入者の声は下の注記で読みやすい形にして渡す (同じ中身を JSON で重ねない)
            continue
        try:
            data = _jload(p)
        except Exception as e:
            print(f"warning: skip unreadable {p}: {e}", file=sys.stderr)
            continue
        if base == "youtube.json":
            data = exclude_title_only(data)
            if isinstance(data, dict) and isinstance(data.get("items"), list):
                data = {**data, "items": video_rejects.drop_rejected(asin, data["items"])}
        if base == "experience.json":
            kept = experience_rejects.drop_rejected(asin, data)
            if kept is not data and not kept["snippets"]:
                continue  # 全部が別の商品の話だった。空の素材を「渡した」と数えない
            data = kept
        if base == "competitors.json" and _trial_book(asin) and isinstance(data, dict):
            # 候補は値段が近いだけのおもちゃ。渡すと「絵本か歯固めか」の選び分けを書く (navi-brain#278)
            data = {**data, "competitors": []}
        if no_web and base == "amazon.json" and isinstance(data, dict) and data.get("item") == amazon_item \
                and set(data) <= {"asin", "fetched_at", "item"}:
            continue  # 上の「amazon.json (対象 ASIN エントリ)」と同じ中身
        per_asin[base] = data

    info_note = _info_note(asin)
    gsc_note = _gsc_note(asin)
    audit_note = _audit_note(asin)
    experience_note = _experience_note(asin)
    voices_note = _voices_note(asin, today=today)
    first_party_note = _first_party_note(asin, no_web=no_web) if no_web else _first_party_note(asin)
    score_note = _score_note(asin)
    series_note = _series_note(asin)
    age_note = _age_note(asin)
    verdict_note = _verdict_note(asin)
    picture_book_note = _paper_book_note(asin) or _picture_book_note(amazon_item)
    if no_web:
        # Web 無しの書き手には出典の注記が要 (無ければ非販売の出典を選べない)。失敗は呼び出し側へ
        sources_note = _sources_note(asin, no_web=True, excerpts=excerpts, fetch=fetch, page_blocks=page_blocks)
    else:
        try:
            sources_note = _sources_note(asin)
        except Exception as e:  # best-effort: 注記が作れなくてもプロンプトは出す
            print(f"warning: sources note failed: {e}", file=sys.stderr)
            sources_note = ""

    if no_web:
        output_rules = _OUTPUT_RULES_NO_WEB
        # §0 文体だけ渡す。§1・2・4・5 はリポジトリの操作と CI の話、§3.5 はテンプレート §4 と同じ。
        # §3 の点数の目安は、サイトの点数を示せなかったときだけ要る
        agents_title = "業務規定 (AGENTS.md の抜粋)"
        agents = _agents_sections(_read("AGENTS.md"), ["0"] if score_note else ["0", "3"])
    else:
        output_rules = _OUTPUT_RULES_REPOLESS.format(today=today, asin=asin)
        agents_title, agents = "業務規定 (AGENTS.md 全文)", _read("AGENTS.md")

    prompt = f"""あなたは知育玩具メディア「おもちゃいろ」の記事生成エージェントです。
{output_rules}

【今回生成する記事の対象 ASIN】: {asin}
このセッションで生成する記事は必ずこの ASIN を対象としてください。

{info_note}

{gsc_note}

{audit_note}

{experience_note}

{voices_note}

{first_party_note}

{score_note}

{series_note}

{age_note}

{verdict_note}

{picture_book_note}

{sources_note}

【本日の日付 (必ず使用)】: {today}
- 出力ファイル名: data/articles/{today}-{asin}.json
- slug フィールド: "{today}-{asin}"
- date フィールド: "{today_iso}"
テンプレートのスキーマ例にある日付は例示なので絶対に流用しないでください。未来日付・過去日付の生成は禁止です。

【価格データの扱い】
- 楽天/Yahoo の価格・URL は同梱の rakuten_matched / yahoo_matched (対象 ASIN 抽出済み) を使い、product.prices.rakuten / product.prices.yahoo に {{ price, url }} を埋める。空配列ならば price=0 / url="" / is_search=true とする。

【比較・選び分け (narrative.how_to_choose) の素材】
- 同梱の per_asin/competitors.json は API 由来の検証済み競合データです。narrative.how_to_choose ではこのデータ内の商品に限り名前・価格・特徴に言及して比較して構いません (テンプレート §5.F)。
- competitors.json に無い商品名・ASIN・価格を比較に持ち出すことは禁止します (品質ゲートで機械検査されます)。

【sources のルール (リポジトリ非接続環境向けの明確化・必読)】
- あなたの環境には google_search と view_text_website ツールがあります。まず対象商品について**必ず検索・URL閲覧で裏取りを試みてください**。
- ただしこの環境では両ツールが失敗することがあります (検索結果なし・サイト取得失敗)。**失敗しても、非販売の 2 サイトを販売ページで代用しないでください** (販売ページは価格・仕様の主張の根拠)。
- ツールで裏取りできなかった場合のフォールバック: 同梱の per_asin データ (news.json / books.json / youtube.json / competitors.json) に含まれる URL は、システム側が実在する API (ニュース検索・Google Books・YouTube Data API) から事前収集した検証済み URL です。**これらを sources に採用して構いません** (タイトル・出典名も同梱データのものを使う)。
- 同梱の per_asin/third_party_sources.json は、システムが事前収集した非販売の第三者候補 URL (レビュー・解説・メディア) です。**sources 候補として優先的に内容を確認し**、裏取りに使えた URL を採用してください。候補に過ぎないので、内容を読めなかった・商品が違う URL は採用しない (#9199。03-invoke-jules と同じ規則)。
- 販売ページ (Amazon / 楽天 / Yahoo の対象商品ページ) は価格・仕様の出典にしてよい。ただし非販売の 2 サイトの代わりにはならない (上の【sources の組み立て】)。
- **claims / review_signals の supporting_source_ids から参照された非販売の出典が、別々のサイトで 2 件以上必須** (品質ゲートで機械検査されます。合計件数の下限は無いので、参照しない出典で件数を埋めない)。

【品質ゲートで機械検査される項目】
product.name の通称ルール (最大 40 字) と機械検査項目は、下記テンプレート §4 / §4.5 に明文化されています (不合格になると公開されません・全項目厳守)。

=== {agents_title} ===
{agents}

=== 記事生成プロンプト (jules/PROMPT_TEMPLATE.md 全文) ===
{_read("jules/PROMPT_TEMPLATE.md")}

=== 入力データ ===
--- amazon.json (対象 ASIN エントリ) ---
{_jdump(amazon_item)}
--- rakuten_matched (対象 ASIN 抽出) ---
{_jdump(rakuten)}
--- yahoo_matched (対象 ASIN 抽出) ---
{_jdump(yahoo)}
"""
    for name, data in per_asin.items():
        prompt += f"--- per_asin/{name} ---\n{_jdump(data)}\n"
    if series_note:
        prompt = prompt.replace(
            "- competitors.json に無い商品名・ASIN・価格を比較に持ち出すことは禁止します (品質ゲートで機械検査されます)。",
            "- competitors.json に無い商品名・ASIN・価格を比較に持ち出すことは禁止します (品質ゲートで機械検査されます)。"
            "ただし上の【同じシリーズの型違い】に挙げた商品は、商品名と対象年齢に限って挙げて構いません。",
        )
    if no_web:
        prompt = _swap_sources_rules_for_no_web(prompt)
        prompt = prompt.replace(f"- 出力ファイル名: data/articles/{today}-{asin}.json\n", "", 1)
        note = _photos_note(photos)
        if note:
            prompt = prompt.replace("【本日の日付 (必ず使用)】", note + "\n\n【本日の日付 (必ず使用)】", 1)
        prompt = re.sub(r"\n{4,}", "\n\n\n", prompt)  # 空の注記が残す空行
    # navi-brain#165 (K の決定): 新発売の品は非販売の出典 1 サイトで足りる。本文の決まり文句の
    # 「2 サイト」「2 件以上必須」を、品質ゲートと同じ値 (source_rules) に揃える。
    if required_non_sales_sites(asin) == 1:
        prompt = (prompt.replace("非販売の 2 サイト", "非販売の 1 サイト")
                  .replace("別々のサイトで 2 件以上必須", "別々のサイトで 1 件以上必須 (新発売のため)"))
    # 検索結果の題名などにも制御文字が混ざりうるので、出口でも消す (source_pages.CTRL_RE の理由)
    import source_pages
    return source_pages.CTRL_RE.sub(" ", prompt)


def main():
    # Windows (cp932 既定) で --print-note / --out 未指定の stdout 出力が壊れるのを防ぐ
    # (03-invoke-jules.yml が動く GitHub Actions ubuntu-latest は元々 UTF-8 だが、
    # ローカル Windows での手動デバッグ実行でも文字化けしないよう明示的に固定する)。
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    ap = argparse.ArgumentParser()
    ap.add_argument("--asin", required=True)
    ap.add_argument("--out", help="出力先ファイル (省略時 stdout)")
    ap.add_argument(
        "--print-note",
        choices=["audit", "experience", "first_party", "sources", "score"],
        help=(
            "指定時は _audit_note/_experience_note/_first_party_note/_sources_note/_score_note の戻り値のみを stdout に出力して終了する"
            " (03-invoke-jules.yml から高頻度に呼ばれる軽量モード。--out は無視される)。"
        ),
    )
    ap.add_argument(
        "--fetch-excerpts", action="store_true",
        help="--print-note sources で、候補ページを開いて抜粋を付ける (navi-brain#117。外部へ HTTP する)",
    )
    ap.add_argument(
        "--no-web", action="store_true",
        help="Web を使えない書き手向け (navi-brain#170)。候補ページを開いて抜粋を付ける (外部へ HTTP する)",
    )
    args = ap.parse_args()

    if args.print_note:
        # best-effort: 03 系と同じく失敗時も空文字・exit 0 (呼び出し側の || echo '' と二重の安全網)
        try:
            if args.print_note == "audit":
                note = _audit_note(args.asin)
            elif args.print_note == "first_party":
                note = _first_party_note(args.asin)
            elif args.print_note == "score":
                note = _score_note(args.asin)
            elif args.print_note == "sources":
                note = _sources_note(args.asin, fetch_excerpts=args.fetch_excerpts)
            else:
                note = _experience_note(args.asin, from_file=True)
        except Exception as e:
            print(f"warning: --print-note {args.print_note} failed: {e}", file=sys.stderr)
            note = ""
        sys.stdout.write(note)
        return 0

    prompt = build_prompt(args.asin, no_web=args.no_web)
    size =len(prompt.encode("utf-8"))
    print(f"prompt size: {size} bytes", file=sys.stderr)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(prompt)
    else:
        sys.stdout.write(prompt)
    return 0


if __name__ == "__main__":
    sys.exit(main())
