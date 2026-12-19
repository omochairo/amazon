"""recover_pending_pr_checks.py

#6609: `pull_request` イベントが GitHub 側で配送されず、required check
(`validate` / `unit-tests`) が 1 件も付かないまま PR が永久 pending になる事故への
自動復旧。#6606 で bot push・human push の両方が未配送になり、3 コミット目でようやく
発火する事故が起きた。トリガー定義側 (paths/branches フィルタ) には原因が無く、
GitHub 側の配送問題 (再現条件未特定)。

## 2026-09-10: 2段構えをやめ、close→reopen 一本化にした `[実]`

当初 (#6807) は「`workflow_dispatch` run が required check として認識されるか」に
ついてリポジトリ内に矛盾する記録があったため、決着させずに2段構え
(段1: `workflow_dispatch` 再実行 → 段2: 15分待って改善しなければ close→reopen)
にして production に測らせる設計だった。

PR #6885 (#6933 で詳細分析) で答えが出た: 段1の `workflow_dispatch` run は
`conclusion: success` で完走したが、その後 **4時間半、介在イベント無しで**
`statusCheckRollup` は空のまま推移した。つまり本リポジトリのブランチ保護設定では
**`workflow_dispatch` は required check を満たさない**。段1は「常に何も解決せず
15分待つだけ」の無駄打ちであることが実地で確定したため、段1を削除して
close→reopen 直行に一本化した (#6609 のコメント参照)。

close→reopen は1 PR につき1回だけ (ラベル `ci-recovery-reopened` で冪等化)。
それでも満たされなければ `recovered_by=none` として諦める (無限ループ禁止)。
draft / fork は対象外 (fork は close→reopen に権限が絡む)。

## 判定に使うフィールド

「required check として満たされているか」は `gh pr list --json statusCheckRollup`
の各エントリの `name` と `conclusion` で判定する (`conclusion == "SUCCESS"`)。
check-run の**存在**ではなく**required context ごとの合否**を見ること。

「head コミットの push 時刻」は GitHub API に直接の相当フィールドが無いため、
head commit の committer date を代理指標として使う ([推] push とほぼ同時に
コミットされる自動化 PR がほとんどなので、5分閾値の粒度では十分な近似)。
正常系の配送は 2〜4 秒に密集しテールが無く、不発時は 20 分待っても発火しない
(#6609 の実測)。両者の差が 500〜1000 倍あるので 5 分の閾値選択に鋭敏さは無い。

## #6808 事後: `commits` を PR_FIELDS から外した理由

`gh pr list --json ...,commits --limit 100` は GraphQL のノード数上限
(500,000) に静的コスト解析で毎回引っかかり exit non-zero で落ちる (open PR が
0 件でも失敗する — 実行時のデータ量ではなく `--limit 100 × commits` の組み
合わせ自体がコスト超過と判定される)。#6809 で schedule を止血停止した。

代わりに head commit の日時は PR 単位で `gh api repos/{repo}/commits/{sha}`
から個別に取る。この呼び出しは `evaluate_pr` が実際に `push_time` を見る
条件 (required check 未充足 かつ checks 皆無 かつ close→reopen 未実施)
のときだけ行う — 満たされている PR や既に対応済みの PR まで律儀に叩くと
API 呼び出しが線形に増えるため。

## 2026-09-21: dirty PR (base が古い) を close→reopen 対象から除外する (#7912)

「checks が 1 件も無い PR」には性質が違う 2 パターンがある:

| 型 | 原因 | close→reopen |
|---|---|---|
| A: 配送不発 (#6609) | GitHub 側で `pull_request` が配送されない | **治る** (本来の対象) |
| B: dirty (#7892) | base が古く GitHub がマージコミットを作れない | **原理的に絶対治らない** |

これまでは区別せず両方に close→reopen を試みていたため、B に対しても
1 PR につき 1 回しか無い close→reopen 枠 (`ci-recovery-reopened` ラベルで
冪等化) を無駄に消費し、その後 `recovered_by=none` に落ちていた (#7853)。

`mergeable == "CONFLICTING"` を専用の action kind (`dirty`) として扱い、
close→reopen を消費せずに「base を取り込めば直る」という別の warning を出す。
`mergeable` は GitHub 側で非同期に計算されるため `UNKNOWN` が返る窓がある
(#7853 は closed 後の取得で `UNKNOWN` だった)。`UNKNOWN` は dirty と誤判定
せず次回 run に判定を持ち越す (close→reopen もまだ消費しない — この窓で
誤って枠を焼くのが今回の本題)。

## 2026-09-21: UNKNOWN 先送りの可視化 / dirty 文言 / summary 矛盾 (#7919, #7915 レビュー残件)

上の `UNKNOWN` 先送りは `noop` に落ちていたため、run ログにも summary にも
一切痕跡が残らなかった。`deferred_unknown` という専用 kind に切り出し、
summary 行にカウンタを足した。さらに push からの経過時間が
`push_threshold_minutes × UNKNOWN_ESCALATE_MULTIPLIER` を超えてなお
`UNKNOWN` のままなら (= GitHub の非同期計算が異常に長引いている)
`Action.escalate=True` にして `::warning::` へ格上げする。

close→reopen 済み (`stage2_done`) の dirty PR は `evaluate_pr` の分岐順の都合上
(`stage2_done` チェックが `mergeable` チェックより先) 引き続き action kind は
`recovered_none` のままだが、`recovered_none_message` で `mergeable` を見て
「close_reopen が dirty には効かない」ことが分かる文言に寄せる。

`dirty` を検出した run で `close_reopened == 0` のときに出ていた
`"no recovery action needed this run"` は summary の `dirty=%d` と矛盾する
(`recovered_none` も dirty も `deferred_unknown` の `escalate` も何らかの
`::warning::` を伴う異常系なので、それらが 0 件のときだけ「何も要らなかった」
と言うべき)。

escalate の閾値は「UNKNOWN が続いた時間」ではなく「push からの経過」で測る
(run をまたぐ状態を持たないため)。cron は `*/15` だが、実際の起動間隔は
GitHub 側の間引きで 2〜5 時間空く (2026-09-17〜21 の run 一覧で実測)。
したがって push から 30 分以上経った PR は、UNKNOWN を初めて観測した run で
即 escalate しうる。main が頻繁に動くこのリポジトリでは dirty PR の
`mergeable` が main の更新ごとに UNKNOWN に戻るので、escalate の警告文は
「詰まっている」と断定せず、観測事実 (push から何分で UNKNOWN) だけを書く。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Set, Tuple

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("recover_pending_pr_checks")

REQUIRED_CONTEXTS = ("validate", "unit-tests")
STAGE2_LABEL = "ci-recovery-reopened"

DEFAULT_PUSH_THRESHOLD_MINUTES = 5

# push_threshold_minutes の何倍、経過してなお mergeable=UNKNOWN のままなら
# 「GitHub 側の非同期計算が異常に長引いている」とみなして ::warning:: に
# 格上げするか (#7919)。6 倍 = デフォルト設定で 30 分。cron は `*/15` だが実際の
# 起動間隔は 2〜5 時間空くので「2 サイクル分 UNKNOWN が続いた」の意味にはならない
# (モジュール docstring 参照)。
UNKNOWN_ESCALATE_MULTIPLIER = 6

PR_FIELDS = (
    "number,headRefName,headRefOid,baseRefName,isDraft,isCrossRepository,"
    "statusCheckRollup,labels,mergeable,autoMergeRequest,author,createdAt"
)

# --- 自動マージ外れの復旧 (2026-11-07) -------------------------------------
#
# required check は全部通ったのに auto-merge が付いていない記事 PR を拾う。
# 05-jules-auto-merge は有効化に失敗しても緑で終わり (::warning:: だけ)、ジョブ内の
# 再試行は「6 分以内に mergeStateStatus=CLEAN になったとき」しか動かない。GitHub が
# 500 を返したり mergeable の計算が遅れたりすると、そのまま 24h 後の
# 45-stale-pr-sweeper (人手) まで誰も拾わなかった (2026-11-04〜06 の 3 日で 3 件:
# #11124 / #11125 / #11289)。
#
# 型が 2 つある:
#   rerun   : PR の head とブランチの実体が一致している。05 の run を再実行すれば
#             スコープ検査からやり直して有効化される (#11125 / #11289 はこれで直った)
#   desync  : GitHub 上の PR の head が古いコミットで止まり、ブランチの実体は先へ
#             進んでいる (#11124)。05 を再実行しても古い head に pin して外れ続ける。
#             close→reopen で PR が実体に同期し、synchronize 相当で 05 が走り直す
#
# どちらも 1 PR につき 1 回だけ (ラベル AUTO_MERGE_RECOVERY_LABEL で冪等化)。
# 再実行は 05 のスコープ検査をそのまま通すので、記事以外のファイルが混ざった PR に
# auto-merge を付けてしまうことはない (ここで auto-merge を直接付けない理由)。
#
# 2026-11-17 (#11311): 31 (engagement queue) / 36 (SNS コピー) も 05 と同じく、
# `gh pr merge --auto` が 1 回失敗すると ::warning:: だけで緑終了し、拾い直しが無かった。
# どちらも作り手が Jules なので下のデータ更新 PR の経路 (作成者で絞る) にも入らない。
# 05 と同じ「自分の run を再実行してスコープ検査からやり直す」で直るので、探す
# workflow を並べる。途中のコミットで別の paths に触れた PR では複数に run が残るので、
# 今の head で走った run を優先して選ぶ (select_auto_merge_run)。
# 作り手の App の PR (30 の書き戻し) は 31 の run があっても、従来どおり下の
# データ更新 PR の経路で App token で直接付ける (recover_auto_merge を参照)。
# 31 / 36 のスコープ外の PR は再実行しても直らないので、1 回だけ空打ちして exhausted
# の警告で人に回る (05 のような auto-merge-skipped は付けない。05 の自動修復と同時に
# 走ると、修復後も古い印が残って復旧を止めるため)。
AUTO_MERGE_WORKFLOW = "05-jules-auto-merge.yml"
AUTO_MERGE_WORKFLOWS = (
    AUTO_MERGE_WORKFLOW,
    "31-engagement-auto-merge.yml",
    "36-sns-copy-auto-merge.yml",
)
AUTO_MERGE_RECOVERY_LABEL = "auto-merge-recovered"
AUTO_MERGE_SKIPPED_LABEL = "auto-merge-skipped"
# 05 は有効化後に最大 6 分 (15s × 24) マージを待つ。終わってから少し置いて、
# GitHub 側の遅れ (mergeable の計算・auto-merge の反映) を誤検知しない。
AUTO_MERGE_GRACE_MINUTES = 20

# --- データ更新 PR の自動マージ外れ (2026-11-07) ---------------------------
#
# 上の復旧は 05 が走った記事 PR だけが対象で、05 の対象外のデータ更新 PR
# (01 / 13 / 34 / home-ops の 21-semantic-related-ruri など約 50 本の作り手) は
# noop だった。作り手はどれも `gh pr create` 直後に 1 回だけ `gh pr merge --auto`
# を叩き、失敗しても ::warning:: で緑終了する。実例: #11299 (home-ops 21 の run
# 42313827936 で有効化に失敗。required check は全部緑・CLEAN のまま止まった)。
#
# 05 のスコープ検査が無いので、ここでは対象を絞って auto-merge を直接付ける:
#   - 作成者が作り手の App (DATA_PR_AUTHORS)。人・Jules・dependabot の PR は触らない
#   - 人の確認を前提に auto-merge を付けない作り手のブランチは除く
#     (MANUAL_REVIEW_BRANCH_PREFIXES。新しくそういう作り手を足したらここにも足す)
#   - mergeable=MERGEABLE のときだけ (UNKNOWN は次の run を待つ。CONFLICTING は
#     付けても base の取り込みが要るので意味が無い)
#   - 1 PR につき 1 回 (記事 PR と同じラベルで冪等化)
DATA_PR_AUTHORS = frozenset({"app/omochairo-fetch-bot"})
MANUAL_REVIEW_BRANCH_PREFIXES = (
    "data/demand-supply-probe-",     # 49 (観測レポート。PR を作るだけ)
    "data/ubersuggest-product-probe-",  # 50
    "data/ubersuggest-llm-judge-",   # home-ops 44
    "pip-compile-hashes/",           # 54 (依存のハッシュ。人が見てからマージ)
)

MERGEABLE_CONFLICTING = "CONFLICTING"
MERGEABLE_UNKNOWN = "UNKNOWN"
MERGEABLE_MERGEABLE = "MERGEABLE"

# --- main が赤い間に落ちた PR の拾い直し (2026-12-07) -----------------------
#
# 2026-12-06 16:00〜12-07 00:46 UTC、固定日付のテストが期限切れになって main ごと
# unit-tests が赤くなり (#12707)、その間に開いた自動 PR 約 30 本が「unit-tests 失敗」の
# まま BLOCKED で残った。main が直っても誰も拾わず、人が 1 本ずつ update-branch した。
# 上の 2 つの復旧はどちらも対象外 (check が付いていれば evaluate_pr は noop、
# auto-merge 復旧は required check が全部緑の PR だけ)。
#
# 失敗した pull_request run を再実行しても、run を作ったときの merge コミットで
# 走り直すので同じテストで落ちる。PR のブランチを main へ追従させて
# (update-branch) 新しい synchronize を起こす必要がある。GITHUB_TOKEN の push は
# workflow を発火しないので、close→reopen と同じ App token で叩く。
#
# 対象を絞る条件 (evaluate_main_red_retrigger):
#   - main の unit-tests (push / schedule の run) が「赤 → 緑」と戻っていて、
#     PR の unit-tests の失敗がその赤の区間に始まっている (main_red_window)。
#     赤・緑は workflow 全体ではなく unit-tests ジョブの結果で見る (44 には
#     k8-py38-imports と main-red-alert も同居していて、それらの失敗で workflow が
#     failure になる)
#   - auto-merge が付いている (作業が終わってマージ待ちの PR)。人やエージェントが
#     まだ push している途中のブランチに merge コミットを足すと、次の push が
#     non-fast-forward で弾かれるので触らない
#   - 1 PR につき 1 回 (ラベル MAIN_RED_RETRIGGER_LABEL。打つ前に付ける)。
#     update-branch が断られる PR (既に main に追いついている・App に権限の無い
#     ファイルを含む等) を 15 分ごとに打ち続けないため。PR は普通すぐマージされるので、
#     別の日の赤にもう一度巻き込まれた PR は 45 の人手に回る
#   - PR 自身の不具合で落ちていたものも、その赤の区間内なら 1 回空打ちする (失敗した
#     テスト名の照合はしない。ログを PR ごとに取る費用に見合わず、空打ちの害は
#     unit-tests 1 回ぶんだけ)
#   - CONFLICTING は update-branch が失敗するので触らない
UNIT_TESTS_WORKFLOW = "44-unit-tests.yml"
UNIT_TESTS_CONTEXT = "unit-tests"
MAIN_RED_RETRIGGER_LABEL = "ci-main-red-retriggered"
# 赤の前の緑が履歴 (MAIN_RUNS_LIMIT 本) に無いとき、最初の赤の何時間前から区間とみなすか。
# 44 は 1 時間ごとに main を回すので、実際の発火は最初の赤の 1 時間以内 [推]
MAIN_RED_LOOKBACK_HOURS = 6
# 緑に戻ってからこれより経った赤は見ない (その間に開いた PR は 45 の人手に回る)
MAIN_RED_RECENT_HOURS = 48
# 1 時間ごとの schedule で 48 時間 = 48 本 + scripts/ への push
MAIN_RUNS_LIMIT = 100
# unit-tests ジョブのこの結果を「赤」とみなす
# --- 検査が始まる前に落ちた required check の再実行 (2026-12-19・#13563) -----
#
# checkout の通信が 3 回とも切れて `validate` が落ちた PR は、check が「付いている」
# ので close→reopen の対象にならず、main は緑なので下の main-red の対象にもならず、
# 誰も拾わなかった。準備の step で落ちた (= 中身を 1 つも検査していない) ものだけを
# 1 回再実行する。検査の step で落ちたものは本物の不合格なので触らない。
# 「1 回だけ」は run の試行回数 (run_attempt) で見るのでラベルは要らない。
SETUP_STEP_PREFIXES = ("Set up job", "Initialize containers", "Run actions/",
                       "Checkout ", "Install ")
# GitHub は 30 日を過ぎた run を再実行できない。毎回失敗し続けないよう手前で外す
SETUP_RERUN_MAX_AGE_DAYS = 25

RED_CONCLUSIONS = ("failure", "timed_out", "startup_failure")
# 1 回の run で update-branch する上限 (App の API を連打しない)
MAIN_RED_MAX_RETRIGGERS = 40


def emit_warning_annotation(message: str) -> None:
    """GitHub Actions の ANNOTATIONS 欄に出す workflow command。

    #7892: logger.warning は stderr に出るだけで、run 一覧・run 詳細の
    ANNOTATIONS 欄には出ない。「close→reopen も尽きて人手が要る」という
    重要な状態が6時間以上どこにも表示されず見落とされた反省から、この
    シグナルだけは stdout に `::warning::` として明示的に出す。
    """
    print(f"::warning::{message}")


def recovered_none_message(pr_number: int, mergeable: Optional[str]) -> str:
    """`recovered_none` (close→reopen 済みで復旧不可) の警告文を作る。

    #7919: `evaluate_pr` は `stage2_done` を `mergeable` より先に見るため、
    close→reopen 済みの dirty PR (#7853 の型) も action kind としては
    `recovered_none` のまま区別できない。だが「close→reopen という手段が
    dirty には原理的に効かない」ことは分かっているので、文言だけ dirty 側に
    寄せて読み手の誤解 (再度 close→reopen すれば直るかも、という期待) を防ぐ。
    """
    if mergeable == MERGEABLE_CONFLICTING:
        return (
            f"pr={pr_number} recovered_by=none "
            "(dirty; base is stale so close_reopen cannot fix this; needs rebase or re-run)"
        )
    return (
        f"pr={pr_number} recovered_by=none "
        "(close_reopen exhausted; needs human)"
    )


def dirty_message(pr_number: int) -> str:
    return (
        f"pr={pr_number} action=dirty "
        "(base is stale, mergeable=CONFLICTING; needs rebase or re-run, not close/reopen)"
    )


def deferred_unknown_escalated_message(pr_number: int,
                                       minutes_since_push: Optional[int] = None) -> str:
    # 「詰まっている」と断定しない: 観測は 1 run 分だけで、main の更新直後なら
    # dirty PR も一時的に UNKNOWN に戻る (モジュール docstring 参照)。
    age = f"{minutes_since_push} min" if minutes_since_push is not None else "well past threshold"
    return (
        f"pr={pr_number} action=deferred_unknown "
        f"(no required checks and mergeable=UNKNOWN {age} after push; "
        "GitHub may still be computing it, will re-evaluate next run)"
    )


@dataclass(frozen=True)
class Action:
    kind: str  # noop | close_reopen | recovered_close_reopen | recovered_none | dirty | deferred_unknown
    # deferred_unknown 専用: push から十分経ってもなお UNKNOWN で、GitHub の
    # 非同期計算が異常に長引いていそうなときに True (#7919)。他の kind では未使用。
    escalate: bool = False


def _parse_ts(value: str) -> dt.datetime:
    """GitHub の ISO 8601 (`2026-08-04T01:23:45Z`) を aware datetime にする。"""
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))


def required_checks_satisfied(status_check_rollup: List[Dict[str, Any]],
                               required: tuple = REQUIRED_CONTEXTS) -> bool:
    """required の全 context が SUCCESS で報告されているか。"""
    ok = {
        row.get("name") for row in status_check_rollup
        if row.get("conclusion") == "SUCCESS"
    }
    return all(name in ok for name in required)


def has_any_required_check(status_check_rollup: List[Dict[str, Any]],
                            required: tuple = REQUIRED_CONTEXTS) -> bool:
    """required のいずれかが (合否問わず) 既に報告されているか。

    報告済み = `pull_request` が少なくとも一度は発火した、とみなせる
    (復旧対象は「一度も発火していない」PR に限る)。
    """
    return any(row.get("name") in required for row in status_check_rollup)


def filter_candidate_prs(prs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """draft と fork (headRepository が別リポジトリ) を除外する。

    fork PR は close→reopen に fork 側の権限が絡むため対象外にする。
    """
    return [pr for pr in prs if not pr.get("isDraft") and not pr.get("isCrossRepository")]


def resolve_push_time(
    pr: Dict[str, Any],
    *,
    required_satisfied: bool,
    has_any_check: bool,
    stage2_done: bool,
    fetch_commit_time,
) -> Optional[dt.datetime]:
    """`evaluate_pr` が実際に push_time を見る条件でだけ commit 時刻を取りに行く。

    その条件は required_satisfied=False かつ has_any_check=False かつ
    stage2_done=False のときだけ (evaluate_pr の分岐を参照)。それ以外は
    None を渡しても結果が変わらないので、余計な `gh api` 呼び出しをしない。
    """
    if required_satisfied or has_any_check or stage2_done:
        return None
    return fetch_commit_time(pr["headRefOid"])


def _parse_commit_date_result(
    returncode: int, stdout: str, stderr: str, head_sha: str
) -> Optional[dt.datetime]:
    if returncode != 0:
        logger.warning("could not fetch commit date for %s: %s", head_sha, stderr.strip())
        return None
    value = stdout.strip()
    if not value:
        logger.warning("empty commit date for %s", head_sha)
        return None
    return _parse_ts(value)


def fetch_head_commit_committed_date(repo: str, head_sha: str) -> Optional[dt.datetime]:
    # check=True にしない: 失敗しても evaluate_pr は push_time=None を noop
    # (安全側) として扱う設計なので、ここで例外を投げて run 全体を落とす
    # 必要が無い。ただし失敗を無言にしない (#6808 の教訓) ため stderr は
    # 必ず logger.warning に出す (_parse_commit_date_result 側)。
    res = subprocess.run(
        ["gh", "api", "-X", "GET", f"repos/{repo}/commits/{head_sha}",
         "-q", ".commit.committer.date"],
        capture_output=True, text=True,
    )
    return _parse_commit_date_result(res.returncode, res.stdout, res.stderr, head_sha)


def has_stage2_label(pr: Dict[str, Any]) -> bool:
    return any(l.get("name") == STAGE2_LABEL for l in (pr.get("labels") or []))


def evaluate_pr(
    *,
    required_satisfied: bool,
    has_any_check: bool,
    stage2_done: bool,
    push_time: Optional[dt.datetime],
    now: dt.datetime,
    mergeable: Optional[str] = None,
    push_threshold_minutes: int = DEFAULT_PUSH_THRESHOLD_MINUTES,
) -> Action:
    """1 PR ぶんの状態から、次に取るアクションを決める純粋関数。"""
    if required_satisfied:
        if stage2_done:
            return Action("recovered_close_reopen")
        return Action("noop")  # 通常配送で満たされた。復旧の出番ではない。

    # ここから required check 未充足
    if stage2_done:
        # close→reopen まで使い切ってなお満たされない。無限ループ禁止 — これ以上は何もしない。
        return Action("recovered_none")
    if has_any_check:
        # pull_request は少なくとも一度発火している = 配送漏れではない
        # (validate/unit-tests 自体の legitimate failure。復旧対象外)。
        return Action("noop")
    if push_time is None:
        return Action("noop")  # push 時刻が取れない = 判定不能。安全側に倒す。
    if now - push_time < dt.timedelta(minutes=push_threshold_minutes):
        return Action("noop")  # まだ実行中かもしれない。誤爆させない。

    # ここから close→reopen を検討する分岐 (#7912)。
    # base が古く GitHub がマージコミットを作れない (dirty) PR は close→reopen
    # しても原理的に直らないので、1 回きりの枠を消費する前に弾く。
    if mergeable == MERGEABLE_CONFLICTING:
        return Action("dirty")
    if mergeable == MERGEABLE_UNKNOWN:
        # GitHub 側の非同期計算がまだ終わっていない。dirty と誤判定しないために
        # close→reopen は消費せず、次回 run で判定し直す (#7853)。ただし noop に
        # 落とすと先送りが summary にもログにも一切現れず永久に気づけない
        # (#7919) ので、専用 kind にして可視化する。push からの経過が
        # 閾値の UNKNOWN_ESCALATE_MULTIPLIER 倍を超えているなら、GitHub 側の
        # 計算が異常に長引いているとみなして ::warning:: に格上げする。
        escalate = now - push_time >= dt.timedelta(
            minutes=push_threshold_minutes * UNKNOWN_ESCALATE_MULTIPLIER
        )
        return Action("deferred_unknown", escalate=escalate)
    return Action("close_reopen")


def evaluate_auto_merge(
    *,
    required_satisfied: bool,
    auto_merge_armed: bool,
    labels: List[str],
    mergeable: Optional[str],
    pr_head_sha: str,
    branch_sha: Optional[str],
    last_run: Optional[Dict[str, Any]],
    now: dt.datetime,
    grace_minutes: int = AUTO_MERGE_GRACE_MINUTES,
) -> str:
    """自動マージ外れの PR に次に取るアクションを返す純粋関数 (2026-11-07)。

    戻り値: noop | rerun | desync | exhausted

    last_run は AUTO_MERGE_WORKFLOWS (05 / 31 / 36) の直近 run (``status`` /
    ``conclusion`` / ``updatedAt`` / ``headSha`` / ``databaseId``)。どれも一度も
    走っていない PR は対象外なので noop。
    """
    if not required_satisfied or auto_merge_armed:
        return "noop"
    if AUTO_MERGE_SKIPPED_LABEL in labels:
        return "noop"  # 05 がスコープ外と判定した。人が中身を見る PR
    if last_run is None:
        return "noop"  # 05 の対象 (記事・ブランドの PR) ではない
    if mergeable == MERGEABLE_CONFLICTING:
        return "noop"  # dirty は base の取り込みが要る。再実行では直らない
    if mergeable == MERGEABLE_UNKNOWN:
        # GitHub 側の計算待ち。evaluate_pr と同じく次の run で判定し直す (#11311)。
        # ここで rerun すると 1 回限りの復旧 (AUTO_MERGE_RECOVERY_LABEL) を、
        # dirty かもしれない PR に使い切ってしまう。
        return "noop"
    if last_run.get("status") != "completed":
        return "noop"  # 05 がまだ動いている
    updated = last_run.get("updatedAt")
    if not updated or now - _parse_ts(updated) < dt.timedelta(minutes=grace_minutes):
        return "noop"  # 終わった直後。GitHub 側の反映待ちかもしれない
    if AUTO_MERGE_RECOVERY_LABEL in labels:
        return "exhausted"  # 1 回試して直らなかった。人に回す
    if branch_sha and branch_sha != pr_head_sha:
        return "desync"
    if last_run.get("headSha") != pr_head_sha:
        return "noop"  # 新しい head の 05 がまだ来ていない (synchronize 待ち)
    return "rerun"


def evaluate_data_pr_auto_merge(
    *,
    required_satisfied: bool,
    auto_merge_armed: bool,
    labels: List[str],
    mergeable: Optional[str],
    author: Optional[str],
    branch: str,
    created_at: Optional[str],
    now: dt.datetime,
    grace_minutes: int = AUTO_MERGE_GRACE_MINUTES,
) -> str:
    """05 の対象外のデータ更新 PR で、auto-merge が外れたものの次のアクション。

    戻り値: noop | arm | exhausted
    """
    if not required_satisfied or auto_merge_armed:
        return "noop"
    if author not in DATA_PR_AUTHORS:
        return "noop"
    if branch.startswith(MANUAL_REVIEW_BRANCH_PREFIXES):
        return "noop"  # 人の確認が前提の作り手
    if AUTO_MERGE_SKIPPED_LABEL in labels:
        return "noop"
    if mergeable != MERGEABLE_MERGEABLE:
        return "noop"
    if not created_at or now - _parse_ts(created_at) < dt.timedelta(minutes=grace_minutes):
        return "noop"  # 作り手の有効化が GitHub 側に反映されるのを待つ
    if AUTO_MERGE_RECOVERY_LABEL in labels:
        return "exhausted"
    return "arm"


# --- I/O 層 (gh CLI 経由。単体テストでは触らない) -----------------------------

def _fetch_last_run(repo: str, workflow: str, branch: str) -> Optional[Dict[str, Any]]:
    res = subprocess.run(
        ["gh", "run", "list", "-R", repo, "--workflow", workflow,
         "--branch", branch, "--limit", "1",
         "--json", "databaseId,status,conclusion,updatedAt,headSha"],
        capture_output=True, text=True,
    )
    if res.returncode != 0:
        logger.warning("could not list %s runs for %s: %s", workflow, branch,
                       (res.stderr or "").strip())
        return None
    runs = json.loads(res.stdout or "[]")
    if not runs:
        return None
    run = dict(runs[0])
    run["workflow"] = workflow
    return run


def select_auto_merge_run(runs: List[Dict[str, Any]],
                          head_sha: Optional[str]) -> Optional[Dict[str, Any]]:
    """workflow ごとの直近 run から、復旧に使う 1 本を選ぶ純粋関数 (#11311)。

    PR の今の head で走った run を優先し、その中で updatedAt が新しいものを選ぶ。
    無ければ全体で updatedAt が新しいもの (evaluate_auto_merge が head の不一致を
    synchronize 待ちとして扱う)。途中のコミットで別の workflow の paths に触れた
    PR で、古い head の run が今の head の run を隠さないようにする。
    """
    if not runs:
        return None
    matching = [r for r in runs if head_sha and r.get("headSha") == head_sha]
    pool = matching or runs
    return max(pool, key=lambda r: r.get("updatedAt") or "")


def fetch_last_auto_merge_run(repo: str, branch: str,
                              head_sha: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """AUTO_MERGE_WORKFLOWS それぞれの直近 run を取り、select_auto_merge_run で選ぶ。

    返す dict には、どの workflow の run かを ``workflow`` に入れる。
    """
    runs = [r for r in (_fetch_last_run(repo, w, branch) for w in AUTO_MERGE_WORKFLOWS)
            if r is not None]
    return select_auto_merge_run(runs, head_sha)


def fetch_branch_sha(repo: str, branch: str) -> Optional[str]:
    res = subprocess.run(
        ["gh", "api", f"repos/{repo}/git/ref/heads/{branch}", "-q", ".object.sha"],
        capture_output=True, text=True,
    )
    if res.returncode != 0:
        logger.warning("could not resolve branch %s: %s", branch, (res.stderr or "").strip())
        return None
    return res.stdout.strip() or None


def mark_auto_merge_recovered(repo: str, pr_number: int) -> None:
    subprocess.run(
        ["gh", "label", "create", AUTO_MERGE_RECOVERY_LABEL, "-R", repo,
         "--color", "ededed",
         "--description", "PR Check Recovery が自動マージ外れの復旧を実施済み"],
        capture_output=True, text=True,
    )
    subprocess.run(["gh", "pr", "edit", str(pr_number), "-R", repo,
                     "--add-label", AUTO_MERGE_RECOVERY_LABEL],
                    check=True, capture_output=True, text=True)


def rerun_auto_merge(repo: str, run_id: int) -> None:
    # App token で叩く (11-link-report-aggregate が同じ App で `gh workflow run` している)。
    # workflow の GITHUB_TOKEN は actions: read のまま据え置く。
    subprocess.run(["gh", "run", "rerun", str(run_id), "-R", repo],
                    check=True, capture_output=True, text=True, env=reopen_env())


def arm_auto_merge(repo: str, pr_number: int, head_sha: str) -> None:
    # 作り手と同じ App token で付ける (GITHUB_TOKEN で付けたマージは後続の push
    # workflow を発火しない)。head が動いていたら付けない (--match-head-commit)。
    subprocess.run(["gh", "pr", "merge", str(pr_number), "-R", repo, "--auto", "--squash",
                    "--delete-branch", "--match-head-commit", head_sha],
                   check=True, capture_output=True, text=True, env=reopen_env())


def recover_auto_merge(repo: str, prs: List[Dict[str, Any]], now: dt.datetime,
                       dry_run: bool) -> Dict[str, int]:
    """required check 済みで auto-merge が外れた記事 PR・データ更新 PR を復旧する。"""
    counts = {"rerun": 0, "desync": 0, "armed": 0, "exhausted": 0}
    for pr in prs:
        rollup = pr.get("statusCheckRollup") or []
        if not required_checks_satisfied(rollup) or pr.get("autoMergeRequest"):
            continue  # 安い条件で先に落とし、API を叩く PR を絞る
        labels = [l.get("name") for l in (pr.get("labels") or [])]
        if AUTO_MERGE_SKIPPED_LABEL in labels:
            continue
        branch = pr["headRefName"]
        author = (pr.get("author") or {}).get("login")
        last_run = fetch_last_auto_merge_run(repo, branch, pr["headRefOid"])
        # 31 / 36 の run があっても、作り手の App が作った PR (30 の engagement queue の
        # 書き戻しなど) は従来どおり App token で直接付ける。31 / 36 の run を再実行すると
        # GITHUB_TOKEN で付くことになり、マージが後続の push workflow を発火しない (#11311)
        if last_run is None or (last_run.get("workflow") != AUTO_MERGE_WORKFLOW
                                and author in DATA_PR_AUTHORS):
            # 05 / 31 / 36 の対象外。作り手の App が作ったデータ更新 PR なら直接付ける
            action = evaluate_data_pr_auto_merge(
                required_satisfied=True,
                auto_merge_armed=False,
                labels=labels,
                mergeable=pr.get("mergeable"),
                author=author,
                branch=branch,
                created_at=pr.get("createdAt"),
                now=now,
            )
            if action == "noop":
                continue
            counts["armed" if action == "arm" else action] += 1
            if action == "exhausted":
                emit_warning_annotation(
                    f"pr={pr['number']} auto_merge_recovery=exhausted "
                    "(data PR: checks passed but auto-merge is still off after one "
                    "recovery; needs human)")
                continue
            logger.info("pr=%s auto_merge_recovery=arm head=%s branch=%s", pr["number"],
                        pr["headRefOid"], branch)
            if dry_run:
                continue
            mark_auto_merge_recovered(repo, pr["number"])
            arm_auto_merge(repo, pr["number"], pr["headRefOid"])
            continue
        action = evaluate_auto_merge(
            required_satisfied=True,
            auto_merge_armed=False,
            labels=labels,
            mergeable=pr.get("mergeable"),
            pr_head_sha=pr["headRefOid"],
            branch_sha=fetch_branch_sha(repo, branch),
            last_run=last_run,
            now=now,
        )
        if action == "noop":
            continue
        counts[action] += 1
        if action == "exhausted":
            emit_warning_annotation(
                f"pr={pr['number']} auto_merge_recovery=exhausted "
                f"workflow={last_run.get('workflow')} conclusion={last_run.get('conclusion')} "
                "(checks passed but auto-merge is still off after one recovery; needs human)")
            continue
        logger.info("pr=%s auto_merge_recovery=%s head=%s workflow=%s", pr["number"], action,
                    pr["headRefOid"], last_run.get("workflow"))
        if dry_run:
            continue
        # 先にラベルを付ける: 操作が途中で落ちても次の run で繰り返さない (無限ループ
        # 禁止)。落ちたら check=True で run が赤くなるので、黙って枠が消えることはない。
        mark_auto_merge_recovered(repo, pr["number"])
        if action == "desync":
            # PR の head が実体に追いつけば synchronize 相当で 05 が走り直す
            env = reopen_env()
            subprocess.run(["gh", "pr", "close", str(pr["number"]), "-R", repo],
                            check=True, capture_output=True, text=True, env=env)
            subprocess.run(["gh", "pr", "reopen", str(pr["number"]), "-R", repo],
                            check=True, capture_output=True, text=True, env=env)
        else:
            rerun_auto_merge(repo, int(last_run["databaseId"]))
    return counts


def main_red_window(
    runs: List[Dict[str, Any]], now: dt.datetime, *,
    lookback_hours: float = MAIN_RED_LOOKBACK_HOURS,
    recent_hours: float = MAIN_RED_RECENT_HOURS,
) -> Optional[Tuple[dt.datetime, dt.datetime]]:
    """main の unit-tests の run 履歴から、直近の「赤の区間」(start, green_at) を返す純粋関数。

    ``runs`` の各要素の ``conclusion`` は unit-tests ジョブの結果 (呼び出し側で
    workflow 全体の結果から差し替える。annotate_unit_tests_conclusions)。

    - 最新の確定 run が success でなければ None (まだ赤い。直ってから拾い直す)
    - 最新から遡って success が続き、その先に赤 (RED_CONCLUSIONS) の連続があれば、
      green_at = 赤の直後の success の開始時刻、start = 赤の直前の success の開始時刻
      (履歴に無ければ最古の赤の lookback_hours 前)
    - 赤が無い、または green_at が recent_hours より古いなら None
    pull_request の run と、未完了・cancelled・skipped は数えない。
    """
    done = [r for r in runs
            if r.get("event") != "pull_request" and r.get("status") == "completed"
            and (r.get("conclusion") == "success" or r.get("conclusion") in RED_CONCLUSIONS)
            and r.get("createdAt")]
    done.sort(key=lambda r: _parse_ts(r["createdAt"]), reverse=True)
    i = 0
    while i < len(done) and done[i]["conclusion"] == "success":
        i += 1
    if i == 0 or i == len(done):
        return None  # 最新が赤 / 履歴に赤が無い
    green_at = _parse_ts(done[i - 1]["createdAt"])
    j = i
    while j < len(done) and done[j]["conclusion"] in RED_CONCLUSIONS:
        j += 1
    if j < len(done):
        start = _parse_ts(done[j]["createdAt"])
    else:
        start = _parse_ts(done[j - 1]["createdAt"]) - dt.timedelta(hours=lookback_hours)
    if now - green_at > dt.timedelta(hours=recent_hours):
        return None
    return start, green_at


def failed_unit_tests_started_at(rollup: List[Dict[str, Any]]) -> Optional[dt.datetime]:
    """head コミットの unit-tests が「落ちたまま」なら、その run の開始時刻を返す。

    同じ名前の check が複数あるとき (再実行など) は、1 つでも成功か実行中なら None
    (もう走り直している)。全部失敗なら一番新しいものの開始時刻。
    """
    entries = [c for c in rollup if c.get("name") == UNIT_TESTS_CONTEXT]
    if not entries:
        return None
    if any(c.get("conclusion") != "FAILURE" for c in entries):
        return None
    started = [_parse_ts(c["startedAt"]) for c in entries if c.get("startedAt")]
    return max(started) if started else None


def evaluate_main_red_retrigger(
    *,
    failed_started_at: Optional[dt.datetime],
    window: Optional[Tuple[dt.datetime, dt.datetime]],
    auto_merge_armed: bool,
    labels: List[str],
    mergeable: Optional[str],
) -> str:
    """main が赤い間に落ちた PR に次に取るアクションを返す純粋関数 ("noop" / "retrigger")。"""
    if failed_started_at is None or window is None or not auto_merge_armed:
        return "noop"
    start, green_at = window
    if not (start <= failed_started_at < green_at):
        return "noop"
    if mergeable == MERGEABLE_CONFLICTING:
        # 打っても失敗する。UNKNOWN は打つ: main が動いた直後は全 PR が UNKNOWN に
        # なりやすく、待つと次の cron (実際は数時間後) まで拾い直しが遅れる。
        # 実は競合していれば update-branch が断るだけ (警告に出る)
        return "noop"
    if MAIN_RED_RETRIGGER_LABEL in labels:
        return "noop"  # 1 PR につき 1 回
    return "retrigger"


def fetch_main_unit_test_runs(repo: str) -> List[Dict[str, Any]]:
    res = subprocess.run(
        ["gh", "run", "list", "-R", repo, "--workflow", UNIT_TESTS_WORKFLOW,
         "--branch", "main", "--limit", str(MAIN_RUNS_LIMIT),
         "--json", "databaseId,conclusion,status,createdAt,event"],
        capture_output=True, text=True,
    )
    if res.returncode != 0:
        logger.error("gh run list (%s) failed: %s", UNIT_TESTS_WORKFLOW,
                     (res.stderr or "").strip() or "(no stderr)")
        raise SystemExit(1)
    return json.loads(res.stdout or "[]")


def fetch_unit_tests_job_conclusion(repo: str, run_id: int) -> Optional[str]:
    """run の中の unit-tests ジョブの結果 (小文字)。取れなければ None。"""
    res = subprocess.run(["gh", "run", "view", str(run_id), "-R", repo, "--json", "jobs"],
                         capture_output=True, text=True)
    if res.returncode != 0:
        logger.warning("gh run view %s failed: %s", run_id, (res.stderr or "").strip())
        return None
    for job in json.loads(res.stdout or "{}").get("jobs") or []:
        if job.get("name") == UNIT_TESTS_CONTEXT:
            return (job.get("conclusion") or "").lower() or None
    return None


def annotate_unit_tests_conclusions(repo: str, runs: List[Dict[str, Any]],
                                    fetch=None) -> List[Dict[str, Any]]:
    """workflow 全体の結果を unit-tests ジョブの結果に差し替える。

    unit-tests が落ちれば workflow も failure になるので、workflow が一度も赤く
    なっていなければジョブを見に行かない (API を叩くのは赤が混じったときだけ)。
    workflow が success の run は unit-tests も success なので取りに行かない。
    """
    fetch = fetch or (lambda rid: fetch_unit_tests_job_conclusion(repo, rid))
    if not any(r.get("conclusion") in RED_CONCLUSIONS for r in runs):
        return runs
    out = []
    for r in runs:
        r = dict(r)
        if (r.get("status") == "completed" and r.get("event") != "pull_request"
                and r.get("conclusion") in RED_CONCLUSIONS and r.get("databaseId")):
            if r.get("conclusion") == "startup_failure":
                pass  # ジョブが 1 つも走っていない。赤のまま扱う
            else:
                r["conclusion"] = fetch(int(r["databaseId"]))
        out.append(r)
    return out


def mark_main_red_retriggered(repo: str, pr_number: int) -> None:
    subprocess.run(["gh", "pr", "edit", str(pr_number), "-R", repo,
                    "--add-label", MAIN_RED_RETRIGGER_LABEL],
                   check=True, capture_output=True, text=True)


def update_pr_branch(repo: str, pr_number: int, head_sha: str) -> None:
    # App token で叩く (GITHUB_TOKEN の push は pull_request を発火しない)。
    # head が動いていたら GitHub が 422 で断る (expected_head_sha)。
    subprocess.run(["gh", "api", "-X", "PUT",
                    f"repos/{repo}/pulls/{pr_number}/update-branch",
                    "-f", f"expected_head_sha={head_sha}"],
                   check=True, capture_output=True, text=True, env=reopen_env())


def recover_main_red_failures(repo: str, prs: List[Dict[str, Any]], now: dt.datetime,
                              dry_run: bool,
                              touched: Optional[Set[int]] = None) -> Dict[str, int]:
    """main が赤い間に unit-tests が落ちた PR を、main が緑に戻ったあと 1 回だけ走り直させる。

    ``touched`` を渡すと、走り直させた PR の番号を足す (後段が二重に触らないため)。
    """
    counts = {"retriggered": 0, "failed": 0}
    failed = [(pr, failed_unit_tests_started_at(pr.get("statusCheckRollup") or []))
              for pr in prs if pr.get("autoMergeRequest")]
    failed = [(pr, t) for pr, t in failed if t is not None]
    if not failed:
        return counts  # 安い条件で先に落とす (run 履歴を取りに行かない)
    runs = annotate_unit_tests_conclusions(repo, fetch_main_unit_test_runs(repo))
    window = main_red_window(runs, now)
    if window is None:
        return counts
    logger.info("main red window: %s .. %s", window[0].isoformat(), window[1].isoformat())
    label_ready = False
    for pr, started in failed:
        action = evaluate_main_red_retrigger(
            failed_started_at=started,
            window=window,
            auto_merge_armed=True,
            labels=[l.get("name") for l in (pr.get("labels") or [])],
            mergeable=pr.get("mergeable"),
        )
        if action == "noop":
            continue
        if counts["retriggered"] + counts["failed"] >= MAIN_RED_MAX_RETRIGGERS:
            logger.info("pr=%s main_red_retrigger=deferred (cap %d reached)",
                        pr["number"], MAIN_RED_MAX_RETRIGGERS)
            continue
        logger.info("pr=%s main_red_retrigger=update_branch head=%s", pr["number"],
                    pr["headRefOid"])
        if touched is not None:
            touched.add(pr["number"])
        if dry_run:
            counts["retriggered"] += 1
            continue
        try:
            if not label_ready:
                ensure_label_exists(repo, MAIN_RED_RETRIGGER_LABEL,
                                    "PR Check Recovery が main の赤の後に update-branch を実施済み")
                label_ready = True
            # 先にラベル: update-branch が断られる PR を次の run で打ち直さない
            mark_main_red_retriggered(repo, pr["number"])
            update_pr_branch(repo, pr["number"], pr["headRefOid"])
        except subprocess.CalledProcessError as e:
            # 1 本の失敗で残りを止めない。ラベルが付いていればこの PR は人に回る
            counts["failed"] += 1
            emit_warning_annotation(
                f"pr={pr['number']} main_red_retrigger=failed: "
                f"{(e.stderr or '').strip()[:200]}")
            continue
        counts["retriggered"] += 1
    return counts


def failed_required_jobs(rollup: List[Dict[str, Any]]) -> List[Tuple[int, dt.datetime]]:
    """落ちたままの required check の (job id, 開始時刻)。

    同じ名前の check に成功か実行中が 1 つでもあれば、もう走り直しているので含めない。
    """
    out = []
    for context in REQUIRED_CONTEXTS:
        entries = [c for c in rollup if c.get("name") == context]
        if not entries or any(c.get("conclusion") != "FAILURE" for c in entries):
            continue
        entries = [c for c in entries if c.get("startedAt")]
        if not entries:
            continue
        latest = max(entries, key=lambda c: _parse_ts(c["startedAt"]))
        m = re.search(r"/actions/runs/[0-9]+/job/([0-9]+)", latest.get("detailsUrl") or "")
        if m:
            out.append((int(m.group(1)), _parse_ts(latest["startedAt"])))
    return out


def failed_before_checks(job: Dict[str, Any]) -> bool:
    """検査の step に入る前に落ちた job か。

    落ちた step が 1 つも無い failure は runner ごと失われたもの (検査の結果ではない)。
    """
    if job.get("conclusion") != "failure":
        return False
    failed = [s.get("name") or "" for s in job.get("steps") or []
              if s.get("conclusion") == "failure"]
    return all(name.startswith(SETUP_STEP_PREFIXES) for name in failed)


def fetch_job(repo: str, job_id: int) -> Dict[str, Any]:
    res = subprocess.run(["gh", "api", f"repos/{repo}/actions/jobs/{job_id}"],
                         check=True, capture_output=True, text=True)
    return json.loads(res.stdout)


def rerun_failed_jobs(repo: str, run_id: int) -> None:
    # App token で叩く (rerun_auto_merge と同じ理由)
    subprocess.run(["gh", "run", "rerun", str(run_id), "-R", repo, "--failed"],
                   check=True, capture_output=True, text=True, env=reopen_env())


def recover_setup_failures(repo: str, prs: List[Dict[str, Any]], now: dt.datetime,
                           dry_run: bool, skip: Set[int] = frozenset()) -> Dict[str, int]:
    """通信エラーなどで検査前に落ちた required check を 1 回だけ再実行する (#13563)。"""
    counts = {"rerun": 0, "exhausted": 0, "failed": 0}
    for pr in prs:
        if pr["number"] in skip:
            continue
        for job_id, started in failed_required_jobs(pr.get("statusCheckRollup") or []):
            if now - started > dt.timedelta(days=SETUP_RERUN_MAX_AGE_DAYS):
                continue
            try:
                job = fetch_job(repo, job_id)
                if not failed_before_checks(job):
                    continue
                if (job.get("run_attempt") or 1) > 1:
                    counts["exhausted"] += 1
                    emit_warning_annotation(
                        f"pr={pr['number']} setup_rerun=exhausted job={job.get('name')} "
                        "(failed before running any check again after a rerun; needs human)")
                    continue
                logger.info("pr=%s setup_rerun=rerun job=%s run=%s", pr["number"],
                            job.get("name"), job["run_id"])
                if not dry_run:
                    rerun_failed_jobs(repo, int(job["run_id"]))
            except subprocess.CalledProcessError as e:
                # 1 本の失敗で残りを止めない (run は main が赤くする)
                counts["failed"] += 1
                emit_warning_annotation(
                    f"pr={pr['number']} setup_rerun=failed: {(e.stderr or '').strip()[:200]}")
                continue
            counts["rerun"] += 1
    return counts


def list_candidate_prs(repo: str) -> List[Dict[str, Any]]:
    res = subprocess.run(
        ["gh", "pr", "list", "-R", repo, "--state", "open", "--base", "main",
         "--limit", "100", "--json", PR_FIELDS],
        capture_output=True, text=True,
    )
    if res.returncode != 0:
        # check=True のままだと CalledProcessError が stderr を飲み込み、run ログに
        # 「exit status 1」しか残らない (2026-09-08 の初回 dry_run で実際に踏んだ)。
        # gh 自身のメッセージを必ず表に出す。
        logger.error("gh pr list failed (exit %s): %s", res.returncode,
                     (res.stderr or "").strip() or "(no stderr)")
        raise SystemExit(1)
    prs = json.loads(res.stdout or "[]")
    return filter_candidate_prs(prs)


def ensure_label_exists(repo: str, label: str,
                        description: str = "PR Check Recovery が close→reopen を実施済み",
                        ) -> None:
    """`close_reopen_pr` が付ける完了マーカーのラベルを用意する。

    #6885: このラベルが repo に存在しないと直後の `--add-label` が exit 1 で
    失敗し、close_reopen_pr が例外で中断して stage2_done が一切記録されない。
    その結果 has_stage2_label が毎回 False のままになり、evaluate_pr は
    「まだやっていない」と誤認して close_reopen を延々と繰り返す
    (無限ループ禁止のはずの安全装置が効かない)。
    `gh label create` は既存ラベルに対して非0 exit するが、それは
    「ラベルは既にある」という望む状態そのものなので結果を見ずに無視してよい。
    """
    subprocess.run(
        ["gh", "label", "create", label, "-R", repo,
         "--color", "ededed",
         "--description", description],
        capture_output=True, text=True,
    )


def reopen_env() -> Optional[Dict[str, str]]:
    """close→reopen に使う環境変数を返す (#8092)。

    GITHUB_TOKEN で reopen しても GitHub の再帰防止で `pull_request` が発火せず、
    required check は付かない (導入以来の回復実績 0 件: #7853 / #8061)。
    ``REOPEN_GH_TOKEN`` (App token) があればそれを ``GH_TOKEN`` として渡す。
    無いとき (手元実行など) は現在の環境のまま動かし、効かない可能性を警告に残す。
    """
    token = os.environ.get("REOPEN_GH_TOKEN", "")
    if not token:
        emit_warning_annotation(
            "REOPEN_GH_TOKEN unset: close→reopen uses the ambient token "
            "(GITHUB_TOKEN reopen does not trigger pull_request, #8092)")
        return None
    env = dict(os.environ)
    env["GH_TOKEN"] = token
    return env


def close_reopen_pr(repo: str, pr_number: int) -> None:
    env = reopen_env()
    subprocess.run(["gh", "pr", "close", str(pr_number), "-R", repo],
                    check=True, capture_output=True, text=True, env=env)
    subprocess.run(["gh", "pr", "reopen", str(pr_number), "-R", repo],
                    check=True, capture_output=True, text=True, env=env)
    ensure_label_exists(repo, STAGE2_LABEL)
    subprocess.run(["gh", "pr", "edit", str(pr_number), "-R", repo,
                     "--add-label", STAGE2_LABEL],
                    check=True, capture_output=True, text=True)


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--repo", default=os.environ.get("REPO"))
    p.add_argument("--push-threshold-minutes", type=int,
                   default=DEFAULT_PUSH_THRESHOLD_MINUTES)
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args()

    if not args.repo:
        logger.error("missing --repo or $REPO")
        return 2

    prs = list_candidate_prs(args.repo)
    now = dt.datetime.now(dt.timezone.utc)

    close_reopened = 0
    recovered = {"close_reopen": 0, "none": 0}
    dirty = 0
    deferred_unknown = 0
    deferred_unknown_escalated = 0

    for pr in prs:
        head_sha = pr["headRefOid"]
        rollup = pr.get("statusCheckRollup") or []
        satisfied = required_checks_satisfied(rollup)
        any_check = has_any_required_check(rollup)
        stage2_done = has_stage2_label(pr)

        push_time = resolve_push_time(
            pr,
            required_satisfied=satisfied,
            has_any_check=any_check,
            stage2_done=stage2_done,
            fetch_commit_time=lambda sha: fetch_head_commit_committed_date(args.repo, sha),
        )

        action = evaluate_pr(
            required_satisfied=satisfied,
            has_any_check=any_check,
            stage2_done=stage2_done,
            push_time=push_time,
            now=now,
            mergeable=pr.get("mergeable"),
            push_threshold_minutes=args.push_threshold_minutes,
        )

        if action.kind == "close_reopen":
            logger.info("pr=%s action=close_reopen head=%s", pr["number"], head_sha)
            if not args.dry_run:
                close_reopen_pr(args.repo, pr["number"])
            close_reopened += 1
        elif action.kind == "recovered_close_reopen":
            logger.info("pr=%s recovered_by=close_reopen", pr["number"])
            recovered["close_reopen"] += 1
        elif action.kind == "recovered_none":
            message = recovered_none_message(pr["number"], pr.get("mergeable"))
            logger.warning(message)
            emit_warning_annotation(message)
            recovered["none"] += 1
        elif action.kind == "dirty":
            message = dirty_message(pr["number"])
            logger.warning(message)
            emit_warning_annotation(message)
            dirty += 1
        elif action.kind == "deferred_unknown":
            logger.info("pr=%s action=deferred_unknown head=%s", pr["number"], head_sha)
            if action.escalate:
                minutes = (int((now - push_time).total_seconds() // 60)
                           if push_time is not None else None)
                message = deferred_unknown_escalated_message(pr["number"], minutes)
                logger.warning(message)
                emit_warning_annotation(message)
                deferred_unknown_escalated += 1
            deferred_unknown += 1
        else:
            logger.debug("pr=%s action=noop", pr["number"])

    auto_merge = recover_auto_merge(args.repo, prs, now, args.dry_run)
    logger.info(
        "auto-merge recovery: rerun=%d desync_reopened=%d data_armed=%d exhausted=%d",
        auto_merge["rerun"], auto_merge["desync"], auto_merge["armed"],
        auto_merge["exhausted"],
    )

    touched: Set[int] = set()
    main_red = recover_main_red_failures(args.repo, prs, now, args.dry_run, touched)
    logger.info(
        "main-red recovery: retriggered=%d failed=%d",
        main_red["retriggered"], main_red["failed"],
    )

    setup = recover_setup_failures(args.repo, prs, now, args.dry_run, skip=touched)
    logger.info("setup-failure recovery: rerun=%d exhausted=%d failed=%d",
                setup["rerun"], setup["exhausted"], setup["failed"])

    logger.info(
        "summary: candidates=%d close_reopened=%d "
        "recovered_close_reopen=%d recovered_none=%d dirty=%d deferred_unknown=%d",
        len(prs), close_reopened,
        recovered["close_reopen"], recovered["none"], dirty, deferred_unknown,
    )
    # recovered_none / dirty / deferred_unknown(escalate 済み) はどれも
    # ::warning:: を伴う異常系なので、close_reopened と併せてこの 4 つが全て 0 の
    # ときだけ「何もしなかった」と言ってよい (#7919: dirty>0 でもこの行が出て
    # summary と矛盾していた。recovered_none>0 でも同じ矛盾が 2026-09-20 の
    # run 35536800101 / 35543469464 で実際に出ていた)。
    if (close_reopened == 0 and recovered["none"] == 0 and dirty == 0
            and deferred_unknown_escalated == 0 and not any(auto_merge.values())
            and not any(main_red.values()) and not any(setup.values())):
        logger.info("no recovery action needed this run")

    # update-branch と再実行の失敗は 1 本ずつ警告して残りを続けたうえで、run を赤くする
    # (警告だけで緑に終わると誰も気づかない)
    return 1 if main_red["failed"] or setup["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
