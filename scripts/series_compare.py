"""シリーズの型違いを比べるページ (navi-brain#211 R2〜R6。K の決定 2026-12-07)。

なぜ: 「ことばずかん プレミアム 違い」のような、同じシリーズの型違いを比べる検索語は、
キャラクター別ハブ (199 本を束ねる広いページ) にも 1 商品の記事にも当たらず、商品記事が
3 本に割れて順位 4〜11 で止まっていた。キャラハブがすでに表示の過半を取っている語
(たまごっち) には作らない。作る条件と撤退の条件は #211 の R2・R5。

ページの中身 (R4):
- 冒頭の分かれ目と「どれを選ぶ」(比べる商品すべてに割り当てる)
- 違いの表。全部の商品で同じ値の列は出さない。年齢・価格・スコアはビルド時の値、
  そのほかの列 (構成・中身など) は書き手が記事の事実から書き、検査を通したもの
- どの型でも変わらない点・高い型を選ぶ境目・向かない人・FAQ
- 価格は本文に書かない (ビルド時に表で描く)。体験 (大きさ・音・子どもの反応) は書かない

載せる商品は、設定の ``models`` (Amazon の商品名に当てる語) で型を決めた記事だけ。
同じ型に当たる記事が 2 本以上あれば点数の高い 1 本だけ (同じ商品の別出品)。
販売中が 2 型を下回る・文章が無い・検査に落ちた日は items を空にする
(is_empty_feature で noindex・sitemap から外れる)。

使い方:
    python scripts/series_compare.py prompt cmp-kotobazukan > prompt.txt   # 書き手への依頼文
    python scripts/series_compare.py gate cmp-kotobazukan                   # data/series_compare/<key>.json の検査
build_category_hubs.run() が build_pages() を呼び、hugo/data/features/<key>.json を書く。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import video_rejects  # noqa: E402
from score_calculator import AXES  # noqa: E402

NARRATIVE_DIR = Path("data/series_compare")
MIN_IN_STOCK = 2
LEAD_MIN, LEAD_MAX = 80, 300
WHY_MIN = 30
AXES_MIN = 2          # 年齢・価格・スコアのほかに、違いのある列がこれだけ要る
SIMILAR_MAX = 0.5

# key は feature_type (hugo/content/<slug>.md の params.feature_type)。"cmp-" で始める。
SERIES_COMPARE: dict[str, dict[str, Any]] = {
    "cmp-kotobazukan": {
        "label": "アンパンマン ことばずかん",
        "url": "/kotobazukan-hikaku/",
        # 型: Amazon の商品名 (per_asin の item.title。無ければ記事の name_full) に当てる語。
        # 上から順に当て、最初に当たった型にする (セットの名前にも Premium が入るので先に当てる)
        "models": [
            {"label": "Premium & ものしりずかん 大集合セット", "pattern": r"ものしりずかん"},
            {"label": "15周年記念BOX", "pattern": r"15周年"},
            {"label": "ことばずかん3000", "pattern": r"ことばずかん\s*3000"},
            {"label": "ことばずかんPremium", "pattern": r"ことばずかん\s*premium"},
        ],
        "require": r"ことばずかん",
        # 本体ではない物 (保護フィルム・ケースなど) と互換品は型に当てない
        "exclude": r"互換|フィルム|ケース|カバー|シール|ステッカー|収納",
        "hub": {"url": "/anpanman-toys/", "label": "アンパンマンのおもちゃの選び方", "series": "ことばずかん"},
        "upgrade_title": "セットや特別な型を選ぶ境目",
    },
    "cmp-dreamswitch": {
        "label": "ドリームスイッチ",
        "upgrade_title": "新モデルと初代を選ぶ境目",
        "url": "/dreamswitch-hikaku/",
        "models": [
            {"label": "ベーシックセット（新モデル）", "pattern": r"ベーシックセット"},
            # 旧シリーズにはキャラクター版 (ディズニー&ピクサー等) や 2 もあるので、それらは初代に混ぜない
            {"label": "初代ドリームスイッチ",
             "pattern": r"^(?!.*(ディズニー|ピクサー|disney|pixar|ドリームスイッチ\s*2|dream\s*switch\s*2)).*動く絵本"},
        ],
        "require": r"ドリーム\s*スイッチ|dream\s*switch",
        "exclude": r"専用ソフト|互換|フィルム|ケース|カバー|シール|ステッカー|収納",
        # 記事の事実だけでは型の違いが書けない (ベーシックセットの記事は内蔵の数・同梱物を持たない) ので、
        # 出典を確かめた事実を足す。ページの「作り方」に出典として出す。数字の検査はこの文の数字も許す
        "extra_facts": [
            {"model": "ベーシックセット（新モデル）",
             "source": {"label": "gamebiz（ベーシックセットのメーカー発表を伝える記事）",
                        "url": "https://gamebiz.jp/news/420867"},
             "facts": ["発売日は2025年10月23日",
                       "シリーズ初のフルモデルチェンジで、従来比で約50%小型化し、寝室から車内まで使いやすくなった",
                       "本体に36種のコンテンツを内蔵",
                       "別売りの専用ソフト12種(アンパンマン・ミッフィー・サンリオ・くまのがっこう・おさるのジョージ・ディズニーなど)を組み合わせて遊べる",
                       "同梱物: 本体・リモコン・台座・専用ソフト1本・電源ケーブル(USB Type-C)",
                       "家族の声で絵本をアフレコできる録音機能、お休み前のストレッチ、スタンプカード機能、ヒーリング音楽がある"]},
            {"model": "初代ドリームスイッチ",
             "source": {"label": "Amazon の商品説明（初代ドリームスイッチ）",
                        "url": "https://www.amazon.co.jp/dp/B07H3NK2S9/"},
             "facts": ["62コンテンツを搭載",
                       "えほん: 日本と世界のおはなし27種類と、にじいろのさかな3種類(日本語/英語)",
                       "童謡13曲(日本語/英語)",
                       "おたのしみ: ひつじかぞえ・ABC・あいうえお・生活習慣が学べるコンテンツ14種",
                       "内容物: 本体・台座・リモコン・ACアダプター・SDカード"]},
        ],
        # 型ではないが記事のある別売りソフト。カードで並べる (比べる対象には入れない)
        "extras": {
            "title": "🧩 別売りの専用ソフト（当サイトに記事のあるもの）",
            "pattern": r"専用ソフト",
            "exclude": r"互換|フィルム|ケース|カバー|シール|ステッカー|収納",
            "note": "ベーシックセットと組み合わせる別売りソフトとして発表されているシリーズです。"
                    "初代ドリームスイッチで使えるかは、このページで集めた情報では確かめられていません。"
                    "購入前にメーカーの案内でご確認ください。",
        },
    },
}

_ASIN_RE = re.compile(r"\bB0[0-9A-Z]{8}\b")


def _norm(s: Any) -> str:
    return unicodedata.normalize("NFKC", str(s or "")).casefold()


def _full_name(asin: str, raw: dict[str, Any], per_asin_dir: Path) -> str:
    import ip_hubs
    item = ip_hubs._amazon_item(per_asin_dir, asin) or {}
    p = raw.get("product") or {}
    return " ".join(str(x) for x in (item.get("title"), p.get("name_full"), p.get("name")) if x)


def model_of(text: str, cfg: dict[str, Any]) -> str | None:
    t = _norm(text)
    if cfg.get("require") and not re.search(_norm(cfg["require"]), t):
        return None
    if cfg.get("exclude") and re.search(_norm(cfg["exclude"]), t):
        return None
    for m in cfg["models"]:
        if re.search(_norm(m["pattern"]), t):
            return m["label"]
    return None


def select_models(key: str, records, raw_index, *, per_asin_dir: Path) -> list[tuple[str, Any]]:
    """``[(型の名前, record)]`` を設定の型の順で返す。同じ型の別出品は点数の高い 1 本だけ。"""
    cfg = SERIES_COMPARE[key]
    best: dict[str, Any] = {}
    for r in records:
        raw = raw_index.get(r.asin)
        if not raw:
            continue
        label = model_of(_full_name(r.asin, raw, per_asin_dir), cfg)
        if label is None:
            continue
        cur = best.get(label)
        if cur is None or (r.ivs_score or 0) > (cur.ivs_score or 0):
            best[label] = r
    return [(m["label"], best[m["label"]]) for m in cfg["models"] if m["label"] in best]


def _in_stock(rec) -> bool:
    """最安値の店で買えるか。availability は Amazon の在庫の文言なので、最安値が楽天・Yahoo のときは見ない
    (Amazon が品切れでも、ほかの店の価格で best_price が付いている)。"""
    import price_overlay
    if not rec.best_price:
        return False
    if rec.best_platform not in (None, "", "Amazon"):
        return True
    return not price_overlay.is_explicitly_unavailable(rec.availability)


# --------------------------------------------------------------------------
# 文章の検査
def _grams(text: str) -> set[str]:
    t = re.sub(r"\s+", "", text)
    return {t[i:i + 3] for i in range(max(0, len(t) - 2))}


def _jaccard(a: str, b: str) -> float:
    ga, gb = _grams(a), _grams(b)
    return len(ga & gb) / len(ga | gb) if ga and gb else 0.0


def _texts(n: dict[str, Any]) -> list[str]:
    out = [str(n.get("lead") or ""), str(n.get("upgrade") or "")]
    for c in n.get("choose") or []:
        out += [str(c.get("when") or ""), str(c.get("why") or "")]
    for ax in n.get("axes") or []:
        out.append(str(ax.get("label") or ""))
        out += [str(v) for v in (ax.get("values") or {}).values()]
    out += [str(x) for x in n.get("same_points") or []]
    out += [str(x) for x in n.get("not_for") or []]
    for f in n.get("faq") or []:
        out += [str(f.get("q") or ""), str(f.get("a") or "")]
    return out


def _is_str(v: Any) -> bool:
    return isinstance(v, str) and bool(v.strip())


def _shape_errors(n: dict[str, Any]) -> list[str]:
    errs: list[str] = []
    for f in ("lead", "upgrade"):
        if not isinstance(n.get(f), str):
            errs.append(f"{f} must be a string")
    for i, c in enumerate(n.get("choose") if isinstance(n.get("choose"), list) else [None]):
        if not isinstance(c, dict) or not all(_is_str(c.get(k)) for k in ("asin", "when", "why")):
            errs.append(f"choose[{i}] must have asin, when, why strings")
    for i, ax in enumerate(n.get("axes") if isinstance(n.get("axes"), list) else [None]):
        if not isinstance(ax, dict) or not _is_str(ax.get("label")) or not isinstance(ax.get("values"), dict)                 or not all(isinstance(v, str) for v in ax["values"].values()):
            errs.append(f"axes[{i}] must have label and values of strings")
    for f in ("same_points", "not_for"):
        v = n.get(f)
        if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
            errs.append(f"{f} must be a list of strings")
    for i, q in enumerate(n.get("faq") if isinstance(n.get("faq"), list) else [None]):
        if not isinstance(q, dict) or not _is_str(q.get("q")) or not _is_str(q.get("a")):
            errs.append(f"faq[{i}] must have q and a strings")
    return errs


def validate(n: Any, asins: list[str], names: list[str]) -> list[str]:
    """違反の一覧 (空なら合格)。asins はページに載る商品 (型の順)。"""
    import ip_hubs as h
    if not isinstance(n, dict):
        return ["not an object"]
    shape = _shape_errors(n)
    if shape:
        return shape  # 形が崩れていると以降の検査も表示も読めない (ビルドを落とさない)
    errs: list[str] = []
    lead = n.get("lead")
    if not isinstance(lead, str) or not (LEAD_MIN <= len(lead) <= LEAD_MAX):
        errs.append(f"lead must be {LEAD_MIN}-{LEAD_MAX} chars")
    choose = n.get("choose")
    if not isinstance(choose, list):
        return errs + ["choose must be a list"]
    got = [str((c or {}).get("asin") or "") for c in choose if isinstance(c, dict)]
    if sorted(got) != sorted(asins):
        errs.append(f"choose must assign every product exactly once: {got} vs {asins}")
    for i, c in enumerate(choose):
        if not isinstance(c, dict) or not str(c.get("when") or "").strip():
            errs.append(f"choose[{i}] when is empty")
        elif len(str(c.get("why") or "")) < WHY_MIN:
            errs.append(f"choose[{i}] why shorter than {WHY_MIN}")
    whens = [str((c or {}).get("when") or "") for c in choose if isinstance(c, dict)]
    for i in range(len(whens)):
        for j in range(i + 1, len(whens)):
            if _jaccard(whens[i], whens[j]) >= SIMILAR_MAX:
                errs.append(f"choose[{i}] and choose[{j}] 'when' too similar")
    axes = n.get("axes")
    if not isinstance(axes, list):
        errs.append("axes must be a list")
        axes = []
    diff_axes = 0
    for i, ax in enumerate(axes):
        vals = (ax or {}).get("values") if isinstance(ax, dict) else None
        if not isinstance(vals, dict) or not str(ax.get("label") or "").strip():
            errs.append(f"axes[{i}] must have label and values")
            continue
        if sorted(vals) != sorted(asins) or any(not str(v).strip() for v in vals.values()):
            errs.append(f"axes[{i}] '{ax.get('label')}' must have a value for every product")
            continue
        if len({_norm(v) for v in vals.values()}) > 1:
            diff_axes += 1
    if diff_axes < AXES_MIN:
        errs.append(f"only {diff_axes} axes differ between products (need {AXES_MIN})")
    for field in ("same_points", "not_for"):
        v = n.get(field)
        if not isinstance(v, list) or not v or any(not isinstance(x, str) or not x.strip() for x in v):
            errs.append(f"{field} must be a non-empty list of strings")
    if not isinstance(n.get("upgrade"), str) or not n["upgrade"].strip():
        errs.append("upgrade must be a string")
    faq = n.get("faq")
    if not isinstance(faq, list) or not (2 <= len(faq) <= 5) or any(
            not isinstance(f, dict) or not str(f.get("q") or "").strip() or not str(f.get("a") or "").strip()
            for f in faq):
        errs.append("faq must have 2-5 q/a")
    allowed = {unicodedata.normalize("NFKC", m) for nm in names for m in h._NUM_RE.findall(nm)}
    for t in _texts(n):
        if _ASIN_RE.search(t):
            errs.append(f"raw ASIN in text: {t[:40]}")
        norm = unicodedata.normalize("NFKC", t).casefold()
        if h._YEN_RE.search(norm):
            errs.append(f"price amount in text: {t[:40]}")
        for w in h._HYPE:
            if w.casefold() in norm:
                errs.append(f"hype word '{w}': {t[:40]}")
        for w in h._PRICE_WORDS:
            if w in norm:
                errs.append(f"price-movement word '{w}': {t[:40]}")
        for m in h._NUM_RE.finditer(norm):
            num = m.group(0)
            if h._AGE_TAIL_RE.match(norm, m.end()) or h._AGE_RANGE_RE.match(norm, m.end()):
                continue
            if num not in allowed:
                errs.append(f"number '{num}' not from ages or product names: {t[:40]}")
    return errs


# --------------------------------------------------------------------------
# ページのデータ
def _entry(label: str, rec, mm: int | None) -> dict[str, Any]:
    return {
        "asin": rec.asin,
        "model": label,
        "name": rec.name,
        "url_internal": f"/products/{rec.asin.lower()}/",
        "image": rec.image,
        "ivs_100": rec.ivs_100,
        "best_price": rec.best_price or None,
        "best_platform": rec.best_platform,
        "amazon_url": rec.amazon_url,
        "age_min_months": rec.age_min_months if rec.age_min_months is not None else mm,
        "in_stock": _in_stock(rec),
    }


# --------------------------------------------------------------------------
# 見た目の部品 (K 2026-12-07「文字ばかりで誰も読まない。通常記事の画像・動画・アフィリエイトを
# 持ってきて文字と交互に」)。どれも商品記事がすでに出しているものを読むだけで、新しく作らない。
# 取れないものは出さない (部品ごとに省略。ページ全体は止めない)。
POSTS_DIR = Path("hugo/content/posts")
GALLERY_MAX = 5
OMCHA_MAX = 3
OMCHA_FILL = 2
IVS_AXES = tuple((k, f"{icon} {label}") for k, icon, label in AXES)
# 良いところ・気になるところから外す語。価格・在庫は日によって変わり、価格はページの表とカードが出す
_PROSCONS_DROP = re.compile(r"価格|円|高め|高価|安い|安価|在庫|品切|入手|Amazon|楽天|Yahoo|コスパ|最安|セール")
_YT_ID = re.compile(r"(?:[?&]v=|youtu\.be/|/embed/)([A-Za-z0-9_-]{11})")
_SHORTCODE = re.compile(r"\{\{[<%].*?[>%]\}\}", re.S)
_REPORT_FLAG = re.compile(r'<a class="link-report-flag".*?</a>', re.S)


def _gallery(rec, per_asin_dir: Path) -> list[str]:
    """商品記事のスライドと同じ画像 (per_asin の amazon.json の image / images)。先頭が主画像。"""
    import ip_hubs
    item = ip_hubs._amazon_item(per_asin_dir, rec.asin) or {}
    urls: list[str] = []
    for u in [rec.image, item.get("image"), *(item.get("images") or [])]:
        if isinstance(u, dict):
            u = u.get("url") or u.get("large")
        if isinstance(u, str) and u.startswith("https://") and u not in urls:
            urls.append(u)
    return urls[:GALLERY_MAX]


def _pros_cons(raw: dict[str, Any]) -> tuple[list[str], list[str]]:
    p = raw.get("product") or {}

    def pick(xs: Any) -> list[str]:
        return [x.strip() for x in (xs or []) if _is_str(x) and not _PROSCONS_DROP.search(x)][:3]
    return pick(p.get("pros")), pick(p.get("cons"))


def _embeds(raw: dict[str, Any], asin: str, per_asin_dir: Path | None) -> list[Any]:
    """記事の youtube_embeds。空なら商品ページと同じく per_asin の youtube.json から補う。"""
    vids = video_rejects.drop_rejected(asin, raw.get("youtube_embeds"))
    if vids or per_asin_dir is None:
        return vids
    try:
        from build_post import _fallback_youtube_embeds
        d: dict[str, Any] = {"product": {"asin": asin}}
        _fallback_youtube_embeds(d, per_asin_dir)
        return list(d.get("youtube_embeds") or [])
    except Exception:  # noqa: BLE001 — 動画が出ないだけ
        return []


def _video(raw: dict[str, Any], require: str, used: set[str], *, asin: str = "",
           per_asin_dir: Path | None = None) -> dict[str, str] | None:
    """記事の youtube_embeds のうち、題にシリーズの語が入っていて、ほかの型でまだ出していない 1 本。"""
    for v in _embeds(raw, asin, per_asin_dir):
        if not isinstance(v, dict):
            continue
        m = _YT_ID.search(str(v.get("url") or ""))
        title = str(v.get("title") or "").strip()
        if not m or m.group(1) in used or not re.search(require, unicodedata.normalize("NFKC", title), re.I):
            continue
        used.add(m.group(1))
        return {"id": m.group(1), "title": title}
    return None


def _price_cards(asin: str, posts_dir: Path) -> str | None:
    """商品記事 (build_post が先に書いた hugo/content/posts/*-<ASIN>.md) の 3 サイトの価格カードを
    そのまま借りる。照合・確度・在庫の表示を商品ページとそろえるため、ここで価格を組み直さない。
    セール告知 (shortcode) と「リンク誤り報告」の旗は外す (データの中では描けない・記事用)。"""
    files = sorted(posts_dir.glob(f"*-{asin}.md"))
    if not files:
        return None
    try:
        s = files[-1].read_text(encoding="utf-8")
    except OSError:
        return None
    i = s.find('<div class="price-cta-grid">')
    j = s.find("\n</div>", i) if i >= 0 else -1
    if i < 0 or j < 0:
        return None
    block = _REPORT_FLAG.sub("", _SHORTCODE.sub("", s[i:j + len("\n</div>")]))
    block = re.sub(r"\n\s*\n+", "\n", block)
    # 切り出しの取り違え (テンプレートが変わった等) で開き・閉じが合わないものは出さない
    if "price-card-cta" not in block or block.count("<div") != block.count("</div>") or "<script" in block:
        return None
    return block


def _omcha(asins: list[str], per_asin_dir: Path, require: str) -> list[dict[str, str]]:
    """おもちゃいろ本編の関連記事 (per_asin/<ASIN>/omcha_related.json)。シリーズの語が題にあるものを先に。"""
    try:
        from build_post import _append_omcha_utm
    except Exception:  # noqa: BLE001
        def _append_omcha_utm(u, _a):  # type: ignore[misc]
            return u
    seen: dict[str, dict[str, Any]] = {}
    for a in asins:
        try:
            d = json.loads((per_asin_dir / a / "omcha_related.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for it in (d.get("items") if isinstance(d, dict) else None) or []:
            if not isinstance(it, dict) or not _is_str(it.get("url")) or not _is_str(it.get("title")):
                continue
            if "thumbnail" not in it:  # 旧スキーマ (build_post._attach_omcha_related と同じ判定)
                continue
            seen.setdefault(it["url"], {**it, "_asin": a})
    def hit(it: dict[str, Any]) -> bool:
        return bool(re.search(require, unicodedata.normalize("NFKC", it["title"]), re.I))
    ranked = sorted(seen.values(), key=lambda it: (not hit(it), -(it.get("score") or 0)))
    # シリーズの語が題にある記事を全部 (最大 OMCHA_MAX)。それが 2 本に満たないときだけ、ほかの関連記事で 2 本まで埋める
    hits = [it for it in ranked if hit(it)]
    if not hits:  # 関係の薄い記事だけなら節ごと出さない (「実際に使って比べた記事」と言えない)
        return []
    ranked = (hits + [it for it in ranked if not hit(it)][:max(0, OMCHA_FILL - len(hits))])[:OMCHA_MAX]
    return [{"url": _append_omcha_utm(it["url"], it["_asin"]), "title": it["title"].strip(),
             "thumbnail": it.get("thumbnail") or ""} for it in ranked]


def _score_bars(picked) -> tuple[list[dict[str, Any]], list[str]]:
    """知育スコアの 4 軸のうち、型で値が違う軸だけ棒で並べる。同じ軸は名前だけ返す。"""
    bars, same = [], []
    for k, label in IVS_AXES:
        vals = [(getattr(r, "ivs_axes", None) or {}).get(k) for _, r in picked]
        if any(not isinstance(v, (int, float)) for v in vals):
            continue
        if len(set(vals)) == 1:
            same.append(label)
            continue
        top = max(vals)
        bars.append({"label": label, "rows": [
            {"model": m, "value": f"{v:g}", "pct": round(v / 5 * 100, 1), "top": v == top, "color": i % 4 + 1}
            for i, ((m, _), v) in enumerate(zip(picked, vals))]})
    return bars, same


def _attach_media(entries: list[dict[str, Any]], picked, raw_index, cfg: dict[str, Any], *,
                  per_asin_dir: Path, posts_dir: Path) -> None:
    import ip_hubs
    used: set[str] = set()
    for e, (_, rec) in zip(entries, picked):
        raw = raw_index.get(rec.asin) or {}

        def voice() -> str | None:
            v = ip_hubs.voice_of(raw, cfg.get("hub") or {}).get("voice")
            return v if v and not _PROSCONS_DROP.search(v) else None
        # 部品ごとに失敗を閉じ込める (1 つ取れなくても、ほかの部品とページは出す)
        for k, fn in (("gallery", lambda: _gallery(rec, per_asin_dir)),
                      ("pros_cons", lambda: _pros_cons(raw)),
                      ("voice", voice),
                      ("video", lambda: _video(raw, cfg["require"], used, asin=rec.asin, per_asin_dir=per_asin_dir)),
                      ("price_cards_html", lambda: _price_cards(rec.asin, posts_dir))):
            try:
                v = fn()
            except Exception as ex:  # noqa: BLE001
                print(f"series_compare: {k} skipped for {rec.asin}: {ex!r}", file=sys.stderr)
                continue
            if k == "pros_cons":
                e["pros"], e["cons"] = v
            elif v:
                e[k] = v


def _extra_fact_texts(cfg: dict[str, Any]) -> list[str]:
    return [t for ef in cfg.get("extra_facts") or [] for t in ef.get("facts") or []]


def is_extra(text: str, cfg: dict[str, Any]) -> bool:
    """型ではない関連品 (別売りソフトなど) の商品名か。"""
    ex = cfg.get("extras")
    if not ex:
        return False
    t = _norm(text)
    if not (re.search(_norm(cfg["require"]), t) and re.search(_norm(ex["pattern"]), t)):
        return False
    if ex.get("exclude") and re.search(_norm(ex["exclude"]), t):
        return False  # ケース・互換品などはソフトとして並べない
    # 型の名前に当たる物 (本体のセット) はソフトとして並べない
    return not any(re.search(_norm(m["pattern"]), t) for m in cfg["models"])


def _extras(cfg: dict[str, Any], records, raw_index, mm_index, per_asin_dir: Path) -> list[dict[str, Any]]:
    """型ではないが記事のある関連品 (別売りソフトなど)。シリーズの語と ``extras.pattern`` の両方に当たるもの。"""
    ex = cfg.get("extras")
    if not ex:
        return []
    out = []
    for r in records:
        raw = raw_index.get(r.asin)
        if not raw:
            continue
        if not is_extra(_full_name(r.asin, raw, per_asin_dir), cfg):
            continue
        e = _entry("", r, mm_index.get(r.asin))
        # 記事の短い名前 (「DREAM SWITCH 専用ソフト」) では見分けが付かないので、Amazon の題の型の語より後ろを出す
        full = _full_name(r.asin, raw, per_asin_dir)
        tail = re.split(ex["pattern"], full, maxsplit=1)
        if len(tail) == 2 and tail[1].strip(" 　:：-"):
            # _full_name は Amazon の題と記事の名前をつないでいるので、後ろのメーカー名から先は落とす
            name = re.split(r"\s(?:セガ|SEGA|sega)", tail[1], maxsplit=1)[0]
            e["name"] = name.strip(" 　:：-")[:60]
        out.append(e)
    out.sort(key=lambda e: e["name"] or "")
    return out


def build_payload(key: str, records, raw_index, mm_index, *, per_asin_dir: Path,
                  generated_at: str, narrative_dir: Path = NARRATIVE_DIR,
                  posts_dir: Path = POSTS_DIR) -> dict[str, Any]:
    cfg = SERIES_COMPARE[key]
    picked = select_models(key, records, raw_index, per_asin_dir=per_asin_dir)
    entries = [_entry(label, r, mm_index.get(r.asin)) for label, r in picked]
    for i, e in enumerate(entries):
        e["color"] = i % 4 + 1  # 型ごとの色 (一覧・棒・詳しい節で同じ色。custom.css の .cmp-c1〜4)
    base = {"generated_at": generated_at, "type": key, "label": cfg["label"], "count": 0, "items": []}
    in_stock = sum(1 for e in entries if e["in_stock"])
    if in_stock < MIN_IN_STOCK:
        return {**base, "skipped": f"in_stock {in_stock} < {MIN_IN_STOCK}"}
    try:
        n = json.loads((narrative_dir / f"{key}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {**base, "skipped": "no narrative"}
    asins = [e["asin"] for e in entries]
    try:
        errs = validate(n, asins, [e["model"] for e in entries] + [e["name"] or "" for e in entries]
                        + _extra_fact_texts(cfg))
    except Exception as e:  # noqa: BLE001 — 検査の想定外の失敗でも配信ビルドは止めない (ページを空にする)
        errs = [f"validate crashed: {e!r}"]
    if errs:
        return {**base, "skipped": "narrative failed: " + "; ".join(errs[:5])}
    by = {e["asin"]: e for e in entries}
    # 違いの表。年齢・価格・スコアはビルド時の値。全部同じ値の列は出さない (R4)
    columns: list[dict[str, Any]] = []
    ages = [e["age_min_months"] for e in entries]
    if len(set(ages)) > 1:
        columns.append({"label": "対象年齢", "kind": "age", "values": ages})
    for ax in n["axes"]:
        vals = [str(ax["values"][a]).strip() for a in asins]
        if len({_norm(v) for v in vals}) > 1:
            columns.append({"label": str(ax["label"]).strip(), "kind": "text", "values": vals})
    # 見た目の部品が取れなくても文章と表は出す (部品ごとに閉じ込める)
    _attach_media(entries, picked, raw_index, cfg, per_asin_dir=per_asin_dir, posts_dir=posts_dir)
    try:
        omcha = _omcha(asins, per_asin_dir, cfg["require"])
    except Exception as e:  # noqa: BLE001
        omcha = []
        print(f"series_compare: omcha skipped for {key}: {e!r}", file=sys.stderr)
    try:
        bars, same_axes = _score_bars(picked)
    except Exception as e:  # noqa: BLE001
        bars, same_axes = [], []
        print(f"series_compare: score bars skipped for {key}: {e!r}", file=sys.stderr)
    choose = [{**by[c["asin"]], "when": c["when"].strip(), "why": c["why"].strip()}
              for c in n["choose"] if c["asin"] in by]
    return {
        **base,
        "count": len(entries),
        "items": entries,
        "compare_page": {
            "hub": cfg.get("hub"),
            "lead": n["lead"].strip(),
            "choose": choose,
            "columns": columns,
            "same_points": [x.strip() for x in n["same_points"]],
            "upgrade": n["upgrade"].strip(),
            "upgrade_title": cfg.get("upgrade_title") or "どの型を選ぶかの境目",
            "not_for": [x.strip() for x in n["not_for"]],
            "faq": [{"q": f["q"].strip(), "a": f["a"].strip()} for f in n["faq"]],
            "extras": ({"title": cfg["extras"]["title"], "note": cfg["extras"].get("note", ""),
                        "items": _extras(cfg, records, raw_index, mm_index, per_asin_dir)}
                       if cfg.get("extras") else None),
            "sources": [ef["source"] for ef in cfg.get("extra_facts") or [] if ef.get("source")],
            "score_bars": bars,
            "same_axes": same_axes,
            "omcha": omcha,
        },
    }


def build_pages(records, raw_index, mm_index, out_hugo: Path, *, per_asin_dir: Path,
                generated_at: str, counts: dict[str, int] | None = None, log=None,
                narrative_dir: Path = NARRATIVE_DIR) -> None:
    for key in SERIES_COMPARE:
        payload = build_payload(key, records, raw_index, mm_index, per_asin_dir=per_asin_dir,
                                generated_at=generated_at, narrative_dir=narrative_dir)
        (out_hugo / f"{key}.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if counts is not None:
            counts[key] = payload["count"]
        if log is not None:
            if payload.get("skipped"):
                log.warning("%s: not built (%s)", key, payload["skipped"])
            else:
                log.info("%s: %d models", key, payload["count"])


def compare_url_for(name_full: str) -> dict[str, Any] | None:
    """商品名がどれかの比較ページの型に当たれば ``{"url", "label"}`` (記事ページからのリンク用)。

    別売りソフトなど (``extras``) の記事なら ``"is_extra": True`` も付ける。型ではないので、
    記事ページは「型の違い」でなく「本体の選び方」としてリンクを出す。
    """
    for cfg in SERIES_COMPARE.values():
        if model_of(name_full, cfg):
            return {"url": cfg["url"], "label": cfg["label"]}
        if is_extra(name_full, cfg):
            return {"url": cfg["url"], "label": cfg["label"], "is_extra": True}
    return None


# --------------------------------------------------------------------------
PROMPT_HEAD = """あなたは知育玩具の比較サイト「おもちゃいろ 知育玩具比較ナビ」の編集者です。
「{label}」の型違いを比べるページの文章を書きます。読者は「どの型を買えばいいか」で迷っている親です。
下の【事実】(各商品の記事から取った、出典を確かめた事実) だけを使って書いてください。

ルール (守らないと自動検査で全部捨てられます):
- 【事実】(products の各項目と more_facts) に無いことは書かない。【事実】に無い発売年・人気・他社の評判・体験 (大きさの感覚・音・子どもの反応) は書かない
- 金額・「最安」「値下がり」は書かない (価格はページが表で出す)。「絶対」「必ず」「最強」「No.1」も使わない
- 数字は年齢・月齢と、商品名・more_facts に入っている数字だけ
- ASIN のコードを本文に書かない (asin 欄にだけ書く)
- 「choose」は全部の商品に 1 件ずつ (計 {n} 件)。when は「どんな子・家庭なら」を互いに違う切り口で。why は {wmin} 字以上で、短所 (cons) も理由に使う
- 「axes」は年齢・価格・スコア以外の比べる項目を 2〜4 個 (例: 構成・中身・遊び方・付属品)。values に全商品の値を短く。全商品で同じになる項目は入れない
- 「same_points」はどの型でも変わらない点を 2〜4 件。「upgrade」は高い型・大きい型を選ぶ境目を 1〜2 文
- 「not_for」はこのシリーズを選ばない方がいい場合を 1〜3 件。「faq」は親が実際に迷う質問 2〜4 件
- 「lead」は {lmin}〜{lmax} 字で、「○○を重く見るなら A、△△なら B」の分かれ目を先に書く
- 文体は「です・ます」

出力は次の形の JSON だけ (前後に説明を付けない):
{{"lead": "...", "choose": [{{"asin": "...", "when": "...", "why": "..."}}], "axes": [{{"label": "...", "values": {{"<asin>": "..."}}}}], "same_points": ["..."], "upgrade": "...", "not_for": ["..."], "faq": [{{"q": "...", "a": "..."}}]}}

【事実】
"""


def build_prompt(key: str, records, raw_index, mm_index, *, per_asin_dir: Path) -> str:
    cfg = SERIES_COMPARE[key]
    products = []
    for label, r in select_models(key, records, raw_index, per_asin_dir=per_asin_dir):
        raw = raw_index[r.asin]
        p = raw.get("product") or {}
        specs = raw.get("technical_specs") or {}
        products.append({
            "asin": r.asin,
            "model": label,
            "name": r.name,
            "target_age": p.get("target_age"),
            "features": list(p.get("features") or [])[:6],
            "specs_other": list(specs.get("other") or [])[:6],
            "pros": list(p.get("pros") or [])[:4],
            "cons": list(p.get("cons") or [])[:3],
            "score_100": r.ivs_100,
        })
    by_model = {ef["model"]: ef.get("facts") or [] for ef in cfg.get("extra_facts") or []}
    for p in products:
        if by_model.get(p["model"]):
            p["more_facts"] = by_model[p["model"]]  # 出典を確かめた事実 (この中の数字も書いてよい)
    head = PROMPT_HEAD.format(label=cfg["label"], n=len(products), wmin=WHY_MIN, lmin=LEAD_MIN, lmax=LEAD_MAX)
    return head + json.dumps({"series": cfg["label"], "products": products}, ensure_ascii=False, indent=1) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cmd", choices=("prompt", "gate"))
    ap.add_argument("key", choices=sorted(SERIES_COMPARE))
    ap.add_argument("--articles", default="data/articles")
    ap.add_argument("--per-asin", default="data/raw/per_asin")
    ap.add_argument("--raw-root", default="data/raw")
    a = ap.parse_args(argv)
    import ip_hubs
    records, raw_index, mm_index = ip_hubs._load_context(Path(a.articles), Path(a.per_asin), Path(a.raw_root))
    if a.cmd == "prompt":
        sys.stdout.write(build_prompt(a.key, records, raw_index, mm_index, per_asin_dir=Path(a.per_asin)))
        return 0
    payload = build_payload(a.key, records, raw_index, mm_index, per_asin_dir=Path(a.per_asin),
                            generated_at="gate")
    if payload.get("skipped"):
        print(f"NG {a.key}: {payload['skipped']}")
        return 1
    print(f"OK {a.key}: {payload['count']} models, {len(payload['compare_page']['columns'])} columns")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
