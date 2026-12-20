"""open_toy_recall_issue.py

#2112: `data/analytics/toy_recall_candidates.json` (fetch_toy_recalls.py 出力) を読み、
当サイト掲載ブランドに該当する消費者庁リコール候補を **単一の Issue** にまとめて
起票し、人手検証 → `hugo/data/toy_safety.json` の brand_recalls への手動 backfill を促す。

設計判断 (open_catalog_brand_issue.py の姉妹):
- 候補は自動投入しない。偽『この商品がリコール』は E-E-A-T を破壊するため、
  brand_recalls への反映は人間が検証して PR する (本 Issue がその worklist)。
- 重複防止マーカー `<!-- toy-recall-candidates -->` で open Issue が既にあれば skip。
- 既に検証済 (brand_recalls 登録済) の rcl は fetch 側で除外済 → 対応分は自然に消える。

#4320 follow-up: `--matches` (verify_toy_recall_matches.py の出力) を渡すと、
matched_asins が付いた候補だけを「要承認」コメントとして既存の open Issue に
追記する (新規 Issue は作らない)。agy 判定は Flash モデルの誤りうる目安なので、
ここでも brand_recalls への自動書き込みはしない — 人間が確認して手動 backfill
する運用は変えない。

一致 0 件のときは、照合結果を open Issue に残して close する (#8721)。#4320 で
「brand_recalls には掲載 ASIN まで特定できたものだけを登録する」と決めたので、
一致 0 件の Issue に人手の作業は残らない。何も書かずにいると、照合済みなのに
未処理に見える Issue が開いたまま残る。ただし次のときは close しない:
- 照合が確定しなかった候補がある (verify_status が answered / no_articles 以外、
  または verify_status の無い古い出力)。agy の故障を「一致なし」として閉じない
- Issue に以前の一致コメントがある (人間の承認待ちを消さない)
"""
from __future__ import annotations

import argparse
import collections
import json
import logging
import os
import pathlib
import subprocess
import sys
try:  # package 実行と素実行の両対応
    from scripts._marker_issue import verified_matches
except ImportError:  # pragma: no cover
    from _marker_issue import verified_matches

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("open_toy_recall_issue")

DEFAULT_IN = "data/analytics/toy_recall_candidates.json"
MARKER = "toy-recall-candidates"
LABELS = "quality,todo"


def find_open_issue_number(repo: str) -> int | None:
    query = (
        f"repo:{repo} is:issue is:open label:quality label:todo "
        f'in:body "{MARKER}"'
    )
    res = subprocess.run(
        ["gh", "api", "-X", "GET", "search/issues",
         "-f", f"q={query}", "-f", "per_page=100"],
        check=True, capture_output=True, text=True,
    )
    # #6622: 検索はトークン一致なので、マーカー名に言及しただけの issue にも当たる。
    # この番号には close / comment をするので、本文にマーカーを持つものだけ採る
    items = verified_matches(json.loads(res.stdout).get("items", []), MARKER)
    return items[0]["number"] if items else None


def has_open_issue(repo: str) -> bool:
    return find_open_issue_number(repo) is not None


def render_body(data: dict) -> str:
    candidates = data.get("candidates") or []
    by_brand: dict[str, list[dict]] = collections.defaultdict(list)
    for c in candidates:
        by_brand[c["brand"]].append(c)
    # ブランドは件数降順 → 各ブランド内は新しい順
    brands_sorted = sorted(by_brand.items(), key=lambda kv: (-len(kv[1]), kv[0]))

    parts = [
        f"<!-- {MARKER} -->",
        "親 issue: #2112 / epic: #1358 (B-5 リコール DB)",
        "",
        "## 概要",
        "",
        f"消費者庁リコール情報サイト「こども向け商品一覧」を走査し、当サイト掲載ブランド "
        f"(`data/brand_taxonomy.yaml`) に該当するリコール **{len(candidates)} 件** を抽出した "
        f"(走査 {data.get('rows_scanned', '?')} 件 / 検証済除外 {data.get('verified_excluded', 0)} 件)。",
        "",
        "⚠ **これは候補リストであり、自動では `brand_recalls` に投入していません。** "
        "偽『この商品がリコール』は E-E-A-T を破壊するため、各事例を詳細ページで人手検証し、"
        "当サイト掲載商品に関係するものだけを `hugo/data/toy_safety.json` の `brand_recalls` に手動追記してください。",
        "",
        f"出典: {data.get('source_url', '')}",
        "",
        f"## 候補 ({len(candidates)} 件 — ブランド別)",
        "",
    ]
    for brand, items in brands_sorted:
        parts.append(f"### {brand} ({len(items)})")
        parts.append("")
        parts.append("| 公示日 | カテゴリ | 商品名 | 詳細 |")
        parts.append("|---|---|---|---|")
        for c in items:
            title = c["title"].replace("|", "／")
            parts.append(
                f"| {c['post_date']} | {c['category']} | {title} | [確認]({c['url']}) |"
            )
        parts.append("")

    parts.extend([
        "## backfill 手順",
        "",
        "1. 各詳細ページを開き、**当サイトが掲載している商品 (またはその同型)** か確認する。",
        "2. 関係するものだけ `hugo/data/toy_safety.json` の `brand_recalls` に canonical ブランド名を"
        "キーとして追記する (スキーマ例):",
        "",
        "```json",
        '"brand_recalls": {',
        '  "<canonical brand>": [',
        '    {',
        '      "date": "YYYY-MM",',
        '      "product": "対象商品名 (詳細ページの表記)",',
        '      "reason": "リコール理由の要約",',
        '      "url": "https://www.recall.caa.go.jp/result/detail.php?rcl=..."',
        '    }',
        '  ]',
        '}',
        "```",
        "",
        "3. ヒット時、商品ページの安全パネルが ⚠ 注意 callout を表示する "
        "(「必ずしもこの商品が対象とは限らない」と明記済)。**掲載商品と無関係なブランド全体の"
        "リコールを安易に入れない** (例: 同ブランドでも全く別カテゴリの商品)。",
        "",
        "## 自動運用",
        "",
        f"- マーカー `<!-- {MARKER} -->` で重複起票防止 (open が 1 件あれば新規起票なし)。",
        "- backfill 済 (brand_recalls に url 登録済) の事例は次回 fetch で自動除外される。",
        "- この Issue を close すると、次回 cron で残り候補を含む新 Issue が起票される。",
        "- K8 の `toy-recall-verify.timer` が候補を agy で掲載 ASIN と照合する。一致があれば"
        "「要承認」コメントを追記し、一致 0 件ならその旨をコメントしてこの Issue を close する。",
    ])
    return "\n".join(parts)


MATCH_COMMENT_MARKER = "toy-recall-asin-match"
NO_MATCH_COMMENT_MARKER = "toy-recall-no-match"


def render_match_comment(
    matches: list[dict], model: str, *, unsettled: list[dict] | None = None,
) -> str:
    """agyが一致ありと判定した候補と、照合が確定しなかった候補をまとめる (#4320 follow-up)。

    人間が確認するのはこのコメントだけでよいようにする — 元Issueの数十件の
    ブランド一致一覧を全部読み直す必要が無いのが狙い。未確定の候補 (`unsettled`) を
    省くと、一致分だけ対応して Issue を閉じたときに見落とすので、ここにも出す。
    """
    parts = [
        f"<!-- {MATCH_COMMENT_MARKER} -->",
        f"## ⚠ ASIN一致の疑い ({len(matches)} 件、要承認)",
        "",
        f"`verify_toy_recall_matches.py` (agy: {model}) が、当サイト掲載商品と一致する"
        "可能性が高いと判定した候補です。**agy の判定は参考情報であり誤検出もあり得ます。**"
        "詳細ページで一次情報を確認したうえで、問題なければ "
        "`hugo/data/toy_safety.json` の `brand_recalls` に `asins` 付きで追記してください。",
        "",
    ]
    for c in matches:
        title = (c.get("title") or "").replace("|", "／")
        asin_links = ", ".join(
            f"[{a}](https://www.amazon.co.jp/dp/{a})" for a in c.get("matched_asins") or []
        )
        parts.append(f"### {c.get('brand', '')} — {title}")
        parts.append("")
        parts.append(f"- 対象ASIN: {asin_links}")
        parts.append(f"- agy判定理由: {c.get('match_reason') or '(理由なし)'}")
        parts.append(f"- 公示日: {c.get('post_date', '')} / 詳細: {c.get('url', '')}")
        parts.append("")
    if unsettled:
        parts += [
            f"## ほかに照合が確定しなかった候補 {len(unsettled)} 件",
            "",
            f"{UNSETTLED_REASONS}**一致なしとは確定していないので、上の一致分に対応しても、"
            "これらを確認するまでこの Issue を close しない。**",
            "",
            RERUN_HINT,
            "",
            *_unsettled_lines(unsettled),
            "",
        ]
    return "\n".join(parts)


# verify_toy_recall_matches.py の SETTLED_STATUSES と同じ値 (照合が終わったとみなせる状態)。
SETTLED_STATUSES = frozenset({"no_articles", "answered"})


def unsettled_candidates(candidates: list[dict]) -> list[dict]:
    """照合が確定しなかった候補。verify_status の無い古い出力も未確定に数える。"""
    return [c for c in candidates if c.get("verify_status") not in SETTLED_STATUSES]


UNSETTLED_REASONS = (
    "照合が確定しない理由は、空応答・timeout・形式不正、"
    "または `match_without_asin` = agy が「一致あり」と答えたが ASIN を特定できない。"
)
RERUN_HINT = (
    "agy の状態を確認し、必要なら K8 で `scripts/toy_recall_verify_cycle.sh` を再実行する "
    "(state file を消すと同じ run を再照合する)。"
)
UNSETTLED_LIST_LIMIT = 20


def _unsettled_lines(unsettled: list[dict]) -> list[str]:
    lines = []
    for c in unsettled[:UNSETTLED_LIST_LIMIT]:
        title = (c.get("title") or "").replace("|", "／")
        url = f" / 詳細: {c['url']}" if c.get("url") else ""
        lines.append(f"- {c.get('brand', '')} — {title} ({c.get('verify_status') or 'status なし'}){url}")
    if len(unsettled) > UNSETTLED_LIST_LIMIT:
        lines.append(f"- … ほか {len(unsettled) - UNSETTLED_LIST_LIMIT} 件")
    return lines


def render_no_match_comment(total: int, model: str, *, closing: bool) -> str:
    parts = [
        f"<!-- {NO_MATCH_COMMENT_MARKER} -->",
        f"## 照合済み: ASIN 一致 0 件 ({total} 件中)",
        "",
        f"`verify_toy_recall_matches.py` (agy: {model}) が、候補 {total} 件すべてを当サイト掲載 ASIN と"
        "照合し、一致は 0 件だった。",
        "",
        "#4320 の方針 (`brand_recalls` には掲載 ASIN まで特定できたものだけを登録し、ブランド一致"
        "だけの候補は登録しない) により、人手で行う作業は無い。",
    ]
    if closing:
        parts += ["", "このため自動で close する。未解決の候補は残り続け、次回 cron の Issue で再び照合される。"]
    else:
        parts += ["", "ただし以前の「ASIN一致の疑い」コメントが承認待ちのため、この Issue は open のまま残す。"]
    return "\n".join(parts)


def render_unsettled_comment(total: int, unsettled: list[dict], model: str) -> str:
    parts = [
        f"<!-- {NO_MATCH_COMMENT_MARKER} -->",
        f"## 照合未完了: 確定しなかった候補 {len(unsettled)} 件 ({total} 件中)",
        "",
        f"`verify_toy_recall_matches.py` (agy: {model}) の照合で、一致は 0 件だったが、"
        f"{len(unsettled)} 件は照合が確定しなかった。{UNSETTLED_REASONS}"
        "**一致なしと確定できないので、この Issue は open のまま残す。**",
        "",
        RERUN_HINT,
        "",
        *_unsettled_lines(unsettled),
    ]
    return "\n".join(parts)


def issue_has_match_comment(repo: str, issue_number: int) -> bool:
    res = subprocess.run(
        ["gh", "issue", "view", str(issue_number), "-R", repo, "--json", "comments"],
        check=True, capture_output=True, text=True,
    )
    comments = json.loads(res.stdout).get("comments") or []
    return any(MATCH_COMMENT_MARKER in (c.get("body") or "") for c in comments)


def post_issue_comment(repo: str, issue_number: int, body: str) -> None:
    subprocess.run(
        ["gh", "issue", "comment", str(issue_number), "-R", repo, "--body", body],
        check=True, capture_output=True, text=True,
    )


def close_issue(repo: str, issue_number: int, body: str) -> None:
    subprocess.run(
        ["gh", "issue", "close", str(issue_number), "-R", repo,
         "--reason", "completed", "--comment", body],
        check=True, capture_output=True, text=True,
    )


def create_issue(repo: str, title: str, body: str) -> str:
    res = subprocess.run(
        ["gh", "issue", "create", "-R", repo,
         "--title", title, "--label", LABELS, "--body", body],
        check=True, capture_output=True, text=True,
    )
    return res.stdout.strip()


def _post_match_comment(args: argparse.Namespace) -> int:
    matches_path = pathlib.Path(args.matches)
    if not matches_path.exists():
        logger.error("matches file not found: %s", matches_path)
        return 2

    data = json.loads(matches_path.read_text(encoding="utf-8"))
    candidates = data.get("candidates") or []
    matched = [c for c in candidates if c.get("matched_asins")]
    if not matched:
        return _report_no_match(args, candidates)

    issue_number = find_open_issue_number(args.repo)
    if issue_number is None:
        logger.warning("no open toy-recall issue found — cannot post match comment")
        return 1

    # 一致が付いた候補は上に出るので、残りだけを未確定として並べる
    unsettled = unsettled_candidates([c for c in candidates if not c.get("matched_asins")])
    body = render_match_comment(matched, args.model, unsettled=unsettled)
    if args.dry_run:
        out = pathlib.Path("_toy_recall_match_comment_preview.md")
        out.write_text(body, encoding="utf-8")
        logger.info("would comment on #%d (body → %s)", issue_number, out)
        return 0

    post_issue_comment(args.repo, issue_number, body)
    logger.info("posted match comment on #%d (%d matches, %d unsettled)",
                issue_number, len(matched), len(unsettled))
    return 0


def _report_no_match(args: argparse.Namespace, candidates: list[dict]) -> int:
    """一致 0 件の照合結果を open Issue に残し、確定していれば close する (#8721)。"""
    if not candidates:
        logger.info("no candidates in matches file — nothing to report")
        return 0
    issue_number = find_open_issue_number(args.repo)
    if issue_number is None:
        logger.info("no ASIN matches and no open toy-recall issue — nothing to report")
        return 0

    unsettled = unsettled_candidates(candidates)
    if unsettled:
        action = "comment"
        body = render_unsettled_comment(len(candidates), unsettled, args.model)
    elif issue_has_match_comment(args.repo, issue_number):
        action = "comment"
        body = render_no_match_comment(len(candidates), args.model, closing=False)
    else:
        action = "close"
        body = render_no_match_comment(len(candidates), args.model, closing=True)

    if args.dry_run:
        out = pathlib.Path("_toy_recall_no_match_preview.md")
        out.write_text(body, encoding="utf-8")
        logger.info("would %s #%d (body → %s)", action, issue_number, out)
        return 0

    if action == "close":
        close_issue(args.repo, issue_number, body)
        logger.info("no ASIN matches (%d candidates) — closed #%d", len(candidates), issue_number)
    else:
        post_issue_comment(args.repo, issue_number, body)
        logger.info("no ASIN matches — commented on #%d without closing (%d unsettled)",
                    issue_number, len(unsettled))
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--input", default=DEFAULT_IN)
    p.add_argument("--repo", default=os.environ.get("REPO"))
    p.add_argument("--dry-run", action="store_true")
    p.add_argument(
        "--matches", default=None,
        help="verify_toy_recall_matches.py の出力。渡すと新規Issue作成の代わりに、"
             "matched_asins が付いた候補と照合が確定しなかった候補を、既存の open Issue にコメント追記する",
    )
    p.add_argument("--model", default="gemini-helium-high", help="--matches 使用時、コメントに記載するモデル名")
    args = p.parse_args()

    if not args.repo:
        logger.error("missing --repo or $REPO")
        return 2

    if args.matches:
        return _post_match_comment(args)

    in_path = pathlib.Path(args.input)
    if not in_path.exists():
        logger.error("input not found: %s", in_path)
        return 2

    data = json.loads(in_path.read_text(encoding="utf-8"))
    candidates = data.get("candidates") or []
    if not candidates:
        logger.info("no candidates — exiting")
        return 0

    title = f"[#2112] おもちゃリコール候補 {len(candidates)} 件 (要人手検証 → brand_recalls)"
    body = render_body(data)

    if args.dry_run:
        out = pathlib.Path("_toy_recall_issue_preview.md")
        out.write_text(body, encoding="utf-8")
        logger.info("would create: %s (body → %s)", title, out)
        return 0

    if has_open_issue(args.repo):
        logger.info("an open toy-recall Issue already exists — skipping create")
        return 0

    url = create_issue(args.repo, title, body)
    logger.info("created: %s", url)
    return 0


if __name__ == "__main__":
    sys.exit(main())
