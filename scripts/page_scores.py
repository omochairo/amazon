"""記事ページに出した知育スコアを ASIN ごとに書き出し・読み込む。

記事ページの点数は build_post.py が価格の補完 (日次観測・楽天/Yahoo の価格・取り扱い
終了) と FAQ サイドカーを当ててから計算する。特集・/price/・ブランドのページを作る
スクリプト (build_feature_lists / build_category_hubs / build_price_dashboard /
build_brand_hub_stats) が記事 JSON から点数を計算し直すと、その補完が無いぶん
記事ページと数点ずれる (2026-12-04 の実測で特集のカード 6,249 枚中 1,853 枚)。

そこで build_post.py が記事ページの front matter に書いたのと同じ値を
``hugo/data/page_scores.json`` に書き、後に走るスクリプトはこれを読む。
配信ビルド (.gitlab-ci.yml の build-site) は build_post.py を先に走らせる。
ファイルが無い・その ASIN が無い (下書き・別の経路で走らせたとき) ときは
呼び出し側の計算に戻る。``hugo/data/*`` は .gitignore 済みでコミットされない。
"""
from __future__ import annotations

import json
import pathlib
from typing import Any, Callable

from score_calculator import ScoreResult

# score_calculator.calculate の breakdown の要素 (compute_ivs_axes が全部読む)
BREAKDOWN_KEYS = frozenset({"brand_tier", "safety_cert", "age_fit", "edu_value",
                            "media_exposure", "multi_market", "price_value"})

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
DEFAULT_PATH = REPO_ROOT / "hugo" / "data" / "page_scores.json"
DEFAULT_ARTICLES_DIR = REPO_ROOT / "data" / "articles"
DEFAULT_POSTS_DIR = REPO_ROOT / "hugo" / "content" / "posts"


def _same_dir(a: Any, b: pathlib.Path) -> bool:
    try:
        return pathlib.Path(a).resolve() == b.resolve()
    except (OSError, TypeError, ValueError):
        return False


def is_production_build(src: Any, dst: Any) -> bool:
    """build_post.py が本番と同じ入出力 (data/articles → hugo/content/posts) で走っているか。

    一時ディレクトリへの試しのビルドや一部の記事だけのビルドで本物のファイルを
    書き換えないよう、このときだけ書き出す。"""
    return _same_dir(src, DEFAULT_ARTICLES_DIR) and _same_dir(dst, DEFAULT_POSTS_DIR)


def load_for(articles_dir: Any) -> dict[str, dict[str, Any]]:
    """本番の記事ディレクトリを読むときだけ書き出した点数を読む。

    テストや別ディレクトリでの実行が、手元に残った page_scores.json に左右されないように
    する (それ以外は空 = 呼び出し側の計算)。"""
    return load() if _same_dir(articles_dir, DEFAULT_ARTICLES_DIR) else {}


def entry_from_meta(meta: dict[str, Any]) -> dict[str, Any] | None:
    """記事ページの front matter から書き出す 1 件を作る (点数が無ければ None)。"""
    total = meta.get("ivs_score_100")
    if not isinstance(total, (int, float)) or isinstance(total, bool):
        return None
    ivs = meta.get("ivs_score")
    breakdown = meta.get("score_breakdown")
    return {
        "total_100": int(total),
        "ivs_score": float(ivs) if isinstance(ivs, (int, float)) else None,
        "breakdown": dict(breakdown) if isinstance(breakdown, dict) else {},
    }


def write(scores: dict[str, dict[str, Any]], path: pathlib.Path | None = None) -> pathlib.Path:
    path = path or DEFAULT_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"scores": scores}, ensure_ascii=False, sort_keys=True),
                    encoding="utf-8")
    return path


def load(path: pathlib.Path | None = None) -> dict[str, dict[str, Any]]:
    """書き出した点数を読む。無い・壊れているときは空 (呼び出し側の計算に戻る)。"""
    path = path or DEFAULT_PATH
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    scores = data.get("scores") if isinstance(data, dict) else None
    return scores if isinstance(scores, dict) else {}


def score_for(
    scores: dict[str, dict[str, Any]],
    asin: Any,
    fallback: Callable[[], ScoreResult],
) -> ScoreResult:
    """記事ページの点数があればそれを、無ければ ``fallback()`` の計算結果を返す。

    rationale は記事ページ側にしか要らないので書き出さない (空のまま)。
    """
    e = scores.get(str(asin or "").upper()) if scores else None
    # 内訳が揃っていない・数でない値は使わない (compute_ivs_axes が全要素を数として読む)
    if (isinstance(e, dict) and _is_num(e.get("total_100"))
            and isinstance(e.get("breakdown"), dict)
            and all(_is_num(e["breakdown"].get(k)) for k in BREAKDOWN_KEYS)):
        ivs = e.get("ivs_score")
        if not _is_num(ivs):
            ivs = round(e["total_100"] / 20.0, 2)  # score_calculator.calculate と同じ
        bd = e.get("breakdown") if isinstance(e.get("breakdown"), dict) else {}
        return ScoreResult(total_100=int(e["total_100"]), ivs_score=float(ivs), breakdown=dict(bd))
    return fallback()


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)
