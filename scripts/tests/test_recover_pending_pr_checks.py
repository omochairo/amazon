"""recover_pending_pr_checks.py の純粋関数を stdlib unittest で検証する (#6609)。

gh は呼ばない (evaluate_pr / filter_candidate_prs / required_checks_satisfied /
has_any_required_check は pure function)。
"""
import datetime as dt
import io
import os
import sys
import unittest
from unittest import mock
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))  # scripts/ を import path に追加

from recover_pending_pr_checks import (  # noqa: E402
    DEFAULT_PUSH_THRESHOLD_MINUTES,
    PR_FIELDS,
    STAGE2_LABEL,
    UNKNOWN_ESCALATE_MULTIPLIER,
    Action,
    _parse_commit_date_result,
    close_reopen_pr,
    deferred_unknown_escalated_message,
    dirty_message,
    emit_warning_annotation,
    evaluate_pr,
    filter_candidate_prs,
    has_any_required_check,
    has_stage2_label,
    recovered_none_message,
    required_checks_satisfied,
    reopen_env,
    resolve_push_time,
)

NOW = dt.datetime(2026, 9, 8, 12, 0, 0, tzinfo=dt.timezone.utc)


def _rollup(**conclusions):
    """{"validate": "SUCCESS", "unit-tests": "FAILURE"} 形式から statusCheckRollup を作る。"""
    return [{"name": name, "conclusion": conclusion} for name, conclusion in conclusions.items()]


class RequiredChecksSatisfiedTests(unittest.TestCase):

    def test_both_success_is_satisfied(self):
        rollup = _rollup(validate="SUCCESS", **{"unit-tests": "SUCCESS"})
        self.assertTrue(required_checks_satisfied(rollup))

    def test_one_missing_is_not_satisfied(self):
        rollup = _rollup(validate="SUCCESS")
        self.assertFalse(required_checks_satisfied(rollup))

    def test_one_failing_is_not_satisfied(self):
        rollup = _rollup(validate="SUCCESS", **{"unit-tests": "FAILURE"})
        self.assertFalse(required_checks_satisfied(rollup))

    def test_empty_rollup_is_not_satisfied(self):
        self.assertFalse(required_checks_satisfied([]))

    def test_unrelated_checks_ignored(self):
        rollup = _rollup(**{"release-on-merge": "SUCCESS"})
        self.assertFalse(required_checks_satisfied(rollup))


class HasAnyRequiredCheckTests(unittest.TestCase):

    def test_present_regardless_of_conclusion(self):
        rollup = _rollup(validate="FAILURE")
        self.assertTrue(has_any_required_check(rollup))

    def test_absent(self):
        rollup = _rollup(**{"release-on-merge": "SUCCESS"})
        self.assertFalse(has_any_required_check(rollup))

    def test_empty(self):
        self.assertFalse(has_any_required_check([]))


class FilterCandidatePrsTests(unittest.TestCase):

    def _pr(self, number, **kw):
        pr = {"number": number, "isDraft": False, "isCrossRepository": False}
        pr.update(kw)
        return pr

    def test_excludes_draft(self):
        prs = [self._pr(1, isDraft=True), self._pr(2)]
        self.assertEqual([p["number"] for p in filter_candidate_prs(prs)], [2])

    def test_excludes_fork(self):
        prs = [self._pr(1, isCrossRepository=True), self._pr(2)]
        self.assertEqual([p["number"] for p in filter_candidate_prs(prs)], [2])

    def test_keeps_same_repo_non_draft(self):
        prs = [self._pr(1), self._pr(2)]
        self.assertEqual([p["number"] for p in filter_candidate_prs(prs)], [1, 2])


class PrFieldsRegressionTests(unittest.TestCase):
    """#6808: `commits` を積んだ `--limit 100` は GraphQL ノード上限で必ず失敗する。

    open PR が 0 件でも落ちる静的コスト解析なので、二度と `commits` を
    PR_FIELDS に足さないことを回帰ガードする。
    """

    def test_commits_field_is_not_requested(self):
        self.assertNotIn("commits", PR_FIELDS.split(","))


class ResolvePushTimeTests(unittest.TestCase):
    """push_time の取得 (`gh api` 呼び出し) を遅延させる条件を、fake で呼び出し回数を数えて検証する。"""

    def _fake_fetch(self):
        calls = []

        def fetch(head_sha):
            calls.append(head_sha)
            return NOW

        return fetch, calls

    def _resolve(self, fetch, **kw):
        base = dict(required_satisfied=False, has_any_check=False, stage2_done=False)
        base.update(kw)
        return resolve_push_time({"headRefOid": "sha123"}, fetch_commit_time=fetch, **base)

    def test_skips_fetch_when_required_satisfied(self):
        fetch, calls = self._fake_fetch()
        self._resolve(fetch, required_satisfied=True)
        self.assertEqual(calls, [])

    def test_skips_fetch_when_has_any_check(self):
        fetch, calls = self._fake_fetch()
        self._resolve(fetch, has_any_check=True)
        self.assertEqual(calls, [])

    def test_skips_fetch_when_stage2_done(self):
        fetch, calls = self._fake_fetch()
        self._resolve(fetch, stage2_done=True)
        self.assertEqual(calls, [])

    def test_fetches_exactly_once_when_all_clear(self):
        fetch, calls = self._fake_fetch()
        result = self._resolve(fetch)
        self.assertEqual(calls, ["sha123"])
        self.assertEqual(result, NOW)


class ParseCommitDateResultTests(unittest.TestCase):
    """commit 時刻取得が失敗 (非0 exit) しても例外を投げず None (= noop) になる。"""

    def test_success(self):
        result = _parse_commit_date_result(0, "2026-09-08T11:55:00Z\n", "", "sha123")
        self.assertEqual(result, dt.datetime(2026, 9, 8, 11, 55, tzinfo=dt.timezone.utc))

    def test_nonzero_exit_returns_none(self):
        result = _parse_commit_date_result(1, "", "not found", "sha123")
        self.assertIsNone(result)

    def test_empty_stdout_returns_none(self):
        result = _parse_commit_date_result(0, "", "", "sha123")
        self.assertIsNone(result)


class EmitWarningAnnotationTests(unittest.TestCase):
    """#7892: recovered_by=none を stdout の GitHub Actions annotation にも出す。"""

    def test_writes_workflow_command_to_stdout(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            emit_warning_annotation("pr=123 recovered_by=none (close_reopen exhausted)")
        self.assertEqual(
            buf.getvalue(), "::warning::pr=123 recovered_by=none (close_reopen exhausted)\n"
        )


class RecoveredNoneMessageTests(unittest.TestCase):
    """#7919: close→reopen 済みでも直らない PR の文言が、dirty かどうかで分かれる。"""

    def test_conflicting_mentions_dirty_not_generic_needs_human(self):
        message = recovered_none_message(123, "CONFLICTING")
        self.assertIn("pr=123", message)
        self.assertIn("dirty", message)
        self.assertNotIn("needs human", message)

    def test_non_conflicting_keeps_generic_needs_human(self):
        message = recovered_none_message(123, "MERGEABLE")
        self.assertIn("needs human", message)
        self.assertNotIn("dirty", message)

    def test_missing_mergeable_keeps_generic_needs_human(self):
        message = recovered_none_message(123, None)
        self.assertIn("needs human", message)


class DirtyMessageTests(unittest.TestCase):

    def test_mentions_pr_number_and_conflicting(self):
        message = dirty_message(123)
        self.assertIn("pr=123", message)
        self.assertIn("CONFLICTING", message)


class DeferredUnknownEscalatedMessageTests(unittest.TestCase):

    def test_mentions_pr_number_and_unknown(self):
        message = deferred_unknown_escalated_message(123)
        self.assertIn("pr=123", message)
        self.assertIn("UNKNOWN", message)

    def test_reports_minutes_since_push_without_claiming_stuck(self):
        message = deferred_unknown_escalated_message(123, 187)
        self.assertIn("187 min", message)
        self.assertNotIn("stuck", message)


class HasStage2LabelTests(unittest.TestCase):

    def test_present(self):
        pr = {"labels": [{"name": STAGE2_LABEL}]}
        self.assertTrue(has_stage2_label(pr))

    def test_absent(self):
        pr = {"labels": [{"name": "auto-merge-skipped"}]}
        self.assertFalse(has_stage2_label(pr))

    def test_no_labels_key(self):
        self.assertFalse(has_stage2_label({}))


class EvaluatePrTests(unittest.TestCase):
    """close→reopen 一本化後の状態遷移をすべて網羅する (#6609 2026-09-10 の設計変更)。"""

    def _eval(self, **kw):
        base = dict(
            required_satisfied=False,
            has_any_check=False,
            stage2_done=False,
            push_time=NOW - dt.timedelta(minutes=10),
            now=NOW,
        )
        base.update(kw)
        return evaluate_pr(**base)

    def test_below_push_threshold_is_noop(self):
        """閾値未満は対象外。"""
        action = self._eval(push_time=NOW - dt.timedelta(minutes=2))
        self.assertEqual(action, Action("noop"))

    def test_push_threshold_boundary_closes_and_reopens(self):
        action = self._eval(push_time=NOW - dt.timedelta(minutes=5))
        self.assertEqual(action, Action("close_reopen"))

    def test_already_has_required_check_is_noop(self):
        """既に checks がある PR は対象外 (pull_request が発火済み = 配送漏れではない)。"""
        action = self._eval(has_any_check=True)
        self.assertEqual(action, Action("noop"))

    def test_unknown_push_time_is_noop(self):
        action = self._eval(push_time=None)
        self.assertEqual(action, Action("noop"))

    def test_eligible_after_threshold_closes_and_reopens(self):
        action = self._eval(push_time=NOW - dt.timedelta(minutes=6))
        self.assertEqual(action, Action("close_reopen"))

    def test_stage2_done_and_now_satisfied_is_recovered_close_reopen(self):
        action = self._eval(stage2_done=True, required_satisfied=True)
        self.assertEqual(action, Action("recovered_close_reopen"))

    def test_stage2_done_and_still_unsatisfied_gives_up(self):
        """close→reopen を1回しかやらない: 済みでまだ満たされなければ recovered_by=none で停止。"""
        action = self._eval(stage2_done=True)
        self.assertEqual(action, Action("recovered_none"))

    def test_stage2_done_never_returns_close_reopen_again(self):
        action = self._eval(stage2_done=True)
        self.assertNotEqual(action.kind, "close_reopen")

    def test_both_recovered_by_values_are_reachable(self):
        kinds = {
            self._eval(stage2_done=True, required_satisfied=True).kind,
            self._eval(stage2_done=True, required_satisfied=False).kind,
        }
        self.assertEqual(kinds, {"recovered_close_reopen", "recovered_none"})

    def test_satisfied_without_any_intervention_history_is_noop(self):
        """通常配送 (pull_request が普通に発火) で満たされた場合は復旧対象ではない。"""
        action = self._eval(required_satisfied=True)
        self.assertEqual(action, Action("noop"))

    def test_conflicting_mergeable_is_dirty_not_close_reopen(self):
        """#7912: base が古く dirty な PR は close→reopen を消費せず dirty を返す。"""
        action = self._eval(mergeable="CONFLICTING")
        self.assertEqual(action, Action("dirty"))

    def test_unknown_mergeable_defers_without_escalation(self):
        """#7912/#7919: mergeable=UNKNOWN は dirty と誤判定せず deferred_unknown に持ち越す。

        経過時間が UNKNOWN_ESCALATE_MULTIPLIER 倍の閾値に達していなければ
        escalate しない (push threshold ちょうど = 5分後、escalate 閾値は 30分後)。
        """
        action = self._eval(mergeable="UNKNOWN", push_time=NOW - dt.timedelta(minutes=6))
        self.assertEqual(action, Action("deferred_unknown", escalate=False))

    def test_unknown_mergeable_past_escalate_threshold_escalates(self):
        """#7919: push から push_threshold_minutes × UNKNOWN_ESCALATE_MULTIPLIER 以上
        経ってもなお UNKNOWN なら escalate=True にする。"""
        minutes = DEFAULT_PUSH_THRESHOLD_MINUTES * UNKNOWN_ESCALATE_MULTIPLIER
        action = self._eval(mergeable="UNKNOWN", push_time=NOW - dt.timedelta(minutes=minutes))
        self.assertEqual(action, Action("deferred_unknown", escalate=True))

    def test_unknown_mergeable_just_below_escalate_threshold_does_not_escalate(self):
        minutes = DEFAULT_PUSH_THRESHOLD_MINUTES * UNKNOWN_ESCALATE_MULTIPLIER - 1
        action = self._eval(mergeable="UNKNOWN", push_time=NOW - dt.timedelta(minutes=minutes))
        self.assertEqual(action, Action("deferred_unknown", escalate=False))

    def test_mergeable_mergeable_still_closes_and_reopens(self):
        """#7912: mergeable=MERGEABLE (衝突無し) は従来通り close→reopen。"""
        action = self._eval(mergeable="MERGEABLE")
        self.assertEqual(action, Action("close_reopen"))

    def test_mergeable_unset_still_closes_and_reopens(self):
        """後方互換: mergeable を渡さない呼び出しは従来通り close→reopen のまま。"""
        action = self._eval()
        self.assertEqual(action, Action("close_reopen"))

    def test_conflicting_below_push_threshold_is_still_noop(self):
        """dirty 判定より push threshold の方が先に効く (誤爆防止が優先)。"""
        action = self._eval(mergeable="CONFLICTING", push_time=NOW - dt.timedelta(minutes=2))
        self.assertEqual(action, Action("noop"))

    def test_conflicting_with_stage2_done_is_recovered_none(self):
        """既に close→reopen 済み (stage2_done) なら dirty 判定より優先して従来通り。"""
        action = self._eval(mergeable="CONFLICTING", stage2_done=True)
        self.assertEqual(action, Action("recovered_none"))


class PrFieldsMergeableRegressionTests(unittest.TestCase):
    """#7912: mergeable を PR_FIELDS に積んでいないと dirty PR を判定できない。"""

    def test_mergeable_field_is_requested(self):
        self.assertIn("mergeable", PR_FIELDS.split(","))


class ReopenTokenTest(unittest.TestCase):
    """#8092: close→reopen は App token (REOPEN_GH_TOKEN) で行う。

    GITHUB_TOKEN の reopen は pull_request を発火しないため、回復実績が 0 件だった。
    """

    def test_reopen_env_swaps_gh_token(self):
        with mock.patch.dict(os.environ, {"GH_TOKEN": "ambient", "REOPEN_GH_TOKEN": "app"}):
            env = reopen_env()
        self.assertEqual(env["GH_TOKEN"], "app")

    def test_reopen_env_without_app_token_warns_and_keeps_ambient(self):
        buf = io.StringIO()
        with mock.patch.dict(os.environ, {"GH_TOKEN": "ambient"}, clear=True), redirect_stdout(buf):
            env = reopen_env()
        self.assertIsNone(env)
        self.assertIn("REOPEN_GH_TOKEN unset", buf.getvalue())

    def test_close_and_reopen_use_app_token_but_label_edit_does_not_need_it(self):
        with mock.patch.dict(os.environ, {"GH_TOKEN": "ambient", "REOPEN_GH_TOKEN": "app"}),                 mock.patch("recover_pending_pr_checks.subprocess.run") as run:
            close_reopen_pr("o/r", 123)
        calls = {c.args[0][2]: c.kwargs.get("env") for c in run.call_args_list if c.args[0][1] == "pr"}
        self.assertEqual(calls["close"]["GH_TOKEN"], "app")
        self.assertEqual(calls["reopen"]["GH_TOKEN"], "app")




class EvaluateAutoMergeTests(unittest.TestCase):
    """required check 済みで auto-merge が外れた記事 PR の復旧判定 (2026-11-07)。

    実例: #11125 / #11289 (05 の有効化が GitHub の 500 で失敗 → 再実行で直った)、
    #11124 (PR の head が古いコミットで止まり、close→reopen で直った)。
    """

    HEAD = "a" * 40

    def _eval(self, **kw):
        from recover_pending_pr_checks import evaluate_auto_merge
        args = dict(
            required_satisfied=True,
            auto_merge_armed=False,
            labels=[],
            mergeable="MERGEABLE",
            pr_head_sha=self.HEAD,
            branch_sha=self.HEAD,
            last_run={"status": "completed", "conclusion": "success",
                      "updatedAt": "2026-09-08T11:00:00Z", "headSha": self.HEAD,
                      "databaseId": 1},
            now=NOW,
        )
        args.update(kw)
        return evaluate_auto_merge(**args)

    def test_checks_passed_but_not_armed_is_rerun(self):
        self.assertEqual(self._eval(), "rerun")

    def test_pr_head_behind_branch_is_desync(self):
        self.assertEqual(self._eval(branch_sha="b" * 40), "desync")

    def test_already_armed_or_checks_not_passed_is_noop(self):
        self.assertEqual(self._eval(auto_merge_armed=True), "noop")
        self.assertEqual(self._eval(required_satisfied=False), "noop")

    def test_not_an_auto_merge_target_is_noop(self):
        # 05 が一度も走っていない PR (記事以外) と、05 がスコープ外と判定した PR
        self.assertEqual(self._eval(last_run=None), "noop")
        self.assertEqual(self._eval(labels=["auto-merge-skipped"]), "noop")

    def test_conflicting_is_noop(self):
        self.assertEqual(self._eval(mergeable="CONFLICTING"), "noop")

    def test_unknown_mergeable_waits_without_using_the_one_shot(self):
        """#11311: mergeable の計算待ちで 1 回限りの rerun / exhausted / desync に進まない。"""
        self.assertEqual(self._eval(mergeable="UNKNOWN"), "noop")
        self.assertEqual(
            self._eval(mergeable="UNKNOWN", labels=["auto-merge-recovered"]), "noop")
        self.assertEqual(self._eval(mergeable="UNKNOWN", branch_sha="b" * 40), "noop")
        # 計算が終われば従来どおり
        self.assertEqual(self._eval(mergeable="MERGEABLE"), "rerun")

    def test_waits_while_05_is_running_or_just_finished(self):
        running = {"status": "in_progress", "updatedAt": "2026-09-08T11:00:00Z",
                   "headSha": self.HEAD, "databaseId": 1}
        self.assertEqual(self._eval(last_run=running), "noop")
        just = {"status": "completed", "updatedAt": "2026-09-08T11:50:00Z",
                "headSha": self.HEAD, "databaseId": 1}
        self.assertEqual(self._eval(last_run=just), "noop")

    def test_newer_head_without_its_05_run_waits(self):
        old = {"status": "completed", "updatedAt": "2026-09-08T11:00:00Z",
               "headSha": "c" * 40, "databaseId": 1}
        self.assertEqual(self._eval(last_run=old), "noop")

    def test_only_once_per_pr(self):
        self.assertEqual(self._eval(labels=["auto-merge-recovered"]), "exhausted")
        self.assertEqual(
            self._eval(labels=["auto-merge-recovered"], branch_sha="b" * 40), "exhausted")

    def test_pr_fields_include_auto_merge_request(self):
        self.assertIn("autoMergeRequest", PR_FIELDS)


class RecoverAutoMergeIoTests(unittest.TestCase):
    """I/O 層: 再実行・close→reopen を呼ぶ順と、dry-run で何もしないこと。"""

    def _pr(self, **kw):
        pr = {"number": 7, "headRefName": "feat/x", "headRefOid": "a" * 40,
              "statusCheckRollup": [{"name": "validate", "conclusion": "SUCCESS"},
                                    {"name": "unit-tests", "conclusion": "SUCCESS"}],
              "labels": [], "mergeable": "MERGEABLE", "autoMergeRequest": None}
        pr.update(kw)
        return pr

    def _run(self, prs, branch_sha, dry_run=False):
        import recover_pending_pr_checks as m
        last = {"status": "completed", "updatedAt": "2026-09-08T11:00:00Z",
                "headSha": "a" * 40, "databaseId": 99}
        with mock.patch.object(m, "fetch_last_auto_merge_run", return_value=last), \
                mock.patch.object(m, "fetch_branch_sha", return_value=branch_sha), \
                mock.patch.object(m, "mark_auto_merge_recovered") as mark, \
                mock.patch.object(m, "rerun_auto_merge") as rerun, \
                mock.patch.object(m.subprocess, "run") as run, \
                mock.patch.object(m, "reopen_env", return_value=None):
            counts = m.recover_auto_merge("o/r", prs, NOW, dry_run)
        return counts, mark, rerun, run

    def test_rerun_marks_then_reruns_05(self):
        counts, mark, rerun, run = self._run([self._pr()], "a" * 40)
        self.assertEqual(counts["rerun"], 1)
        mark.assert_called_once_with("o/r", 7)
        rerun.assert_called_once_with("o/r", 99)
        run.assert_not_called()

    def test_desync_closes_and_reopens(self):
        counts, mark, rerun, run = self._run([self._pr()], "b" * 40)
        self.assertEqual(counts["desync"], 1)
        rerun.assert_not_called()
        cmds = [c.args[0][:3] for c in run.call_args_list]
        self.assertEqual(cmds, [["gh", "pr", "close"], ["gh", "pr", "reopen"]])

    def test_dry_run_changes_nothing(self):
        counts, mark, rerun, run = self._run([self._pr()], "a" * 40, dry_run=True)
        self.assertEqual(counts["rerun"], 1)
        mark.assert_not_called()
        rerun.assert_not_called()
        run.assert_not_called()

    def test_armed_pr_is_not_even_queried(self):
        import recover_pending_pr_checks as m
        with mock.patch.object(m, "fetch_last_auto_merge_run") as last:
            m.recover_auto_merge("o/r", [self._pr(autoMergeRequest={"x": 1})], NOW, False)
        last.assert_not_called()


class EvaluateDataPrAutoMergeTests(unittest.TestCase):
    """05 の対象外のデータ更新 PR の自動マージ外れ (2026-11-07)。

    実例: #11299 (home-ops 21-semantic-related-ruri が `gh pr merge --auto` に失敗し、
    ::warning:: だけで緑終了。required check は全部緑・CLEAN のまま止まった)。
    """

    def _eval(self, **kw):
        from recover_pending_pr_checks import evaluate_data_pr_auto_merge
        args = dict(
            required_satisfied=True,
            auto_merge_armed=False,
            labels=[],
            mergeable="MERGEABLE",
            author="app/omochairo-fetch-bot",
            branch="semantic-related-data/42313827936",
            created_at="2026-09-08T11:00:00Z",
            now=NOW,
        )
        args.update(kw)
        return evaluate_data_pr_auto_merge(**args)

    def test_bot_data_pr_with_checks_passed_is_armed(self):
        self.assertEqual(self._eval(), "arm")

    def test_already_armed_or_checks_not_passed_is_noop(self):
        self.assertEqual(self._eval(auto_merge_armed=True), "noop")
        self.assertEqual(self._eval(required_satisfied=False), "noop")

    def test_human_jules_dependabot_prs_are_not_touched(self):
        for login in ("omochairo", "google-labs-jules[bot]", "app/dependabot", None):
            self.assertEqual(self._eval(author=login), "noop", login)

    def test_manual_review_lanes_are_not_armed(self):
        for branch in ("data/demand-supply-probe-1", "data/ubersuggest-product-probe-1",
                       "data/ubersuggest-llm-judge-1", "pip-compile-hashes/1"):
            self.assertEqual(self._eval(branch=branch), "noop", branch)
        # 同じ data/ でも自動マージする作り手は対象
        self.assertEqual(self._eval(branch="data/fetch-2026-11-07"), "arm")

    def test_only_mergeable(self):
        self.assertEqual(self._eval(mergeable="UNKNOWN"), "noop")
        self.assertEqual(self._eval(mergeable="CONFLICTING"), "noop")
        self.assertEqual(self._eval(mergeable=None), "noop")

    def test_waits_after_creation(self):
        self.assertEqual(self._eval(created_at="2026-09-08T11:50:00Z"), "noop")
        self.assertEqual(self._eval(created_at=None), "noop")

    def test_skipped_label_is_noop_and_only_once(self):
        self.assertEqual(self._eval(labels=["auto-merge-skipped"]), "noop")
        self.assertEqual(self._eval(labels=["auto-merge-recovered"]), "exhausted")

    def test_pr_fields_include_author_and_created_at(self):
        fields = PR_FIELDS.split(",")
        self.assertIn("author", fields)
        self.assertIn("createdAt", fields)


class RecoverDataPrAutoMergeIoTests(unittest.TestCase):
    """I/O 層: 05 が走っていないデータ PR は、ラベル → auto-merge の順で 1 回だけ付ける。"""

    def _pr(self, **kw):
        pr = {"number": 11299, "headRefName": "semantic-related-data/42313827936",
              "headRefOid": "d" * 40,
              "statusCheckRollup": [{"name": "validate", "conclusion": "SUCCESS"},
                                    {"name": "unit-tests", "conclusion": "SUCCESS"}],
              "labels": [], "mergeable": "MERGEABLE", "autoMergeRequest": None,
              "author": {"login": "app/omochairo-fetch-bot"},
              "createdAt": "2026-09-08T10:00:00Z"}
        pr.update(kw)
        return pr

    def _run(self, prs, dry_run=False):
        import recover_pending_pr_checks as m
        calls = []
        with mock.patch.object(m, "fetch_last_auto_merge_run", return_value=None), \
                mock.patch.object(m, "fetch_branch_sha") as sha, \
                mock.patch.object(m, "mark_auto_merge_recovered",
                                  side_effect=lambda *a: calls.append("mark")) as mark, \
                mock.patch.object(m, "rerun_auto_merge") as rerun, \
                mock.patch.object(m.subprocess, "run",
                                  side_effect=lambda *a, **k: calls.append(a[0])) as run, \
                mock.patch.object(m, "reopen_env", return_value=None):
            counts = m.recover_auto_merge("o/r", prs, NOW, dry_run)
        return counts, calls, mark, rerun, sha

    def test_marks_then_arms_with_head_pin(self):
        counts, calls, mark, rerun, sha = self._run([self._pr()])
        self.assertEqual(counts["armed"], 1)
        self.assertEqual(calls[0], "mark")
        self.assertEqual(calls[1][:4], ["gh", "pr", "merge", "11299"])
        self.assertIn("--auto", calls[1])
        self.assertEqual(calls[1][calls[1].index("--match-head-commit") + 1], "d" * 40)
        rerun.assert_not_called()
        sha.assert_not_called()

    def test_dry_run_changes_nothing(self):
        counts, calls, mark, rerun, _ = self._run([self._pr()], dry_run=True)
        self.assertEqual(counts["armed"], 1)
        self.assertEqual(calls, [])

    def test_human_pr_without_05_run_is_left_alone(self):
        counts, calls, *_ = self._run([self._pr(author={"login": "omochairo"})])
        self.assertEqual(counts["armed"], 0)
        self.assertEqual(calls, [])


class SelectAutoMergeRunTests(unittest.TestCase):
    """#11311: 05 / 31 / 36 の直近 run から、今の head で走ったものを優先して選ぶ。"""

    def _r(self, wf, sha, updated):
        return {"workflow": wf, "headSha": sha, "updatedAt": updated}

    def test_workflows_cover_05_31_36(self):
        import recover_pending_pr_checks as m
        self.assertEqual(m.AUTO_MERGE_WORKFLOWS, (
            "05-jules-auto-merge.yml",
            "31-engagement-auto-merge.yml",
            "36-sns-copy-auto-merge.yml",
        ))

    def test_empty_is_none(self):
        from recover_pending_pr_checks import select_auto_merge_run
        self.assertIsNone(select_auto_merge_run([], "a" * 40))

    def test_head_match_beats_newer_stale_run(self):
        from recover_pending_pr_checks import select_auto_merge_run
        old05 = self._r("05", "o" * 40, "2026-09-08T11:30:00Z")
        cur36 = self._r("36", "a" * 40, "2026-09-08T11:00:00Z")
        self.assertIs(select_auto_merge_run([old05, cur36], "a" * 40), cur36)

    def test_stale_05_does_not_hide_current_31(self):
        from recover_pending_pr_checks import select_auto_merge_run
        old05 = self._r("05", "o" * 40, "2026-09-08T10:00:00Z")
        cur31 = self._r("31", "a" * 40, "2026-09-08T11:00:00Z")
        self.assertIs(select_auto_merge_run([old05, cur31], "a" * 40), cur31)

    def test_several_matches_pick_newest(self):
        from recover_pending_pr_checks import select_auto_merge_run
        a = self._r("05", "a" * 40, "2026-09-08T10:00:00Z")
        b = self._r("31", "a" * 40, "2026-09-08T11:00:00Z")
        self.assertIs(select_auto_merge_run([a, b], "a" * 40), b)

    def test_no_match_falls_back_to_newest(self):
        from recover_pending_pr_checks import select_auto_merge_run
        a = self._r("05", "o" * 40, "2026-09-08T10:00:00Z")
        b = self._r("36", "p" * 40, "2026-09-08T11:00:00Z")
        self.assertIs(select_auto_merge_run([a, b], "a" * 40), b)


class FetchLastAutoMergeRunTests(unittest.TestCase):
    """#11311: 3 本の workflow を全部見て、select_auto_merge_run で選ぶ。"""

    def _fetch(self, runs_by_workflow, head="a" * 40):
        import recover_pending_pr_checks as m
        asked = []

        def fake(repo, workflow, branch):
            asked.append(workflow)
            run = runs_by_workflow.get(workflow)
            return None if run is None else dict(run, workflow=workflow)

        with mock.patch.object(m, "_fetch_last_run", side_effect=fake):
            got = m.fetch_last_auto_merge_run("o/r", "feat/x", head)
        return got, asked

    def test_sns_copy_pr_finds_36(self):
        got, asked = self._fetch({"36-sns-copy-auto-merge.yml": {
            "databaseId": 36, "headSha": "a" * 40, "updatedAt": "2026-09-08T11:00:00Z"}})
        self.assertEqual(got["databaseId"], 36)
        self.assertEqual(got["workflow"], "36-sns-copy-auto-merge.yml")
        self.assertEqual(len(asked), 3)

    def test_no_run_anywhere_is_none(self):
        got, asked = self._fetch({})
        self.assertIsNone(got)
        self.assertEqual(len(asked), 3)

    def test_fetch_last_run_tags_workflow(self):
        import recover_pending_pr_checks as m
        out = mock.Mock(returncode=0, stdout='[{"databaseId": 5, "status": "completed"}]',
                        stderr="")
        with mock.patch.object(m.subprocess, "run", return_value=out) as run:
            got = m._fetch_last_run("o/r", "31-engagement-auto-merge.yml", "b")
        self.assertEqual(got, {"databaseId": 5, "status": "completed",
                               "workflow": "31-engagement-auto-merge.yml"})
        cmd = run.call_args.args[0]
        self.assertEqual(cmd[cmd.index("--workflow") + 1], "31-engagement-auto-merge.yml")

    def test_fetch_last_run_error_is_none(self):
        import recover_pending_pr_checks as m
        out = mock.Mock(returncode=1, stdout="", stderr="boom")
        with mock.patch.object(m.subprocess, "run", return_value=out):
            self.assertIsNone(m._fetch_last_run("o/r", "36-sns-copy-auto-merge.yml", "b"))


class RecoverSnsPrAutoMergeIoTests(unittest.TestCase):
    """#11311: Jules の SNS PR は 31 / 36 を再実行し、作り手の App の PR は直接付ける。"""

    def _pr(self, **kw):
        pr = {"number": 11700, "headRefName": "add-sns-copy-json-1", "headRefOid": "e" * 40,
              "statusCheckRollup": [{"name": "validate", "conclusion": "SUCCESS"},
                                    {"name": "unit-tests", "conclusion": "SUCCESS"}],
              "labels": [], "mergeable": "MERGEABLE", "autoMergeRequest": None,
              "author": {"login": "google-labs-jules[bot]"},
              "createdAt": "2026-09-08T10:00:00Z"}
        pr.update(kw)
        return pr

    def _run(self, pr, workflow):
        import recover_pending_pr_checks as m
        last = {"status": "completed", "conclusion": "success",
                "updatedAt": "2026-09-08T11:00:00Z", "headSha": "e" * 40,
                "databaseId": 3636, "workflow": workflow}
        calls = []
        with mock.patch.object(m, "fetch_last_auto_merge_run", return_value=last) as fetch, \
                mock.patch.object(m, "fetch_branch_sha", return_value="e" * 40), \
                mock.patch.object(m, "mark_auto_merge_recovered") as mark, \
                mock.patch.object(m, "rerun_auto_merge") as rerun, \
                mock.patch.object(m.subprocess, "run",
                                  side_effect=lambda *a, **k: calls.append(a[0])), \
                mock.patch.object(m, "reopen_env", return_value=None):
            counts = m.recover_auto_merge("o/r", [pr], NOW, False)
        return counts, mark, rerun, calls, fetch

    def test_reruns_36_for_jules_pr(self):
        counts, mark, rerun, calls, fetch = self._run(self._pr(), "36-sns-copy-auto-merge.yml")
        self.assertEqual(counts["rerun"], 1)
        mark.assert_called_once_with("o/r", 11700)
        rerun.assert_called_once_with("o/r", 3636)
        self.assertEqual(calls, [])
        fetch.assert_called_once_with("o/r", "add-sns-copy-json-1", "e" * 40)

    def test_reruns_31_for_jules_engagement_pr(self):
        counts, _, rerun, _, _ = self._run(
            self._pr(headRefName="jules/engagement-1"), "31-engagement-auto-merge.yml")
        self.assertEqual(counts["rerun"], 1)
        rerun.assert_called_once_with("o/r", 3636)

    def test_fetch_bot_pr_with_31_run_is_armed_directly(self):
        # 30 の engagement queue の書き戻し。App token で付ける従来の経路を保つ
        pr = self._pr(headRefName="sns-engagement-publish/1-1",
                      author={"login": "app/omochairo-fetch-bot"})
        counts, mark, rerun, calls, _ = self._run(pr, "31-engagement-auto-merge.yml")
        self.assertEqual(counts["armed"], 1)
        self.assertEqual(counts["rerun"], 0)
        rerun.assert_not_called()
        mark.assert_called_once_with("o/r", 11700)
        self.assertEqual(calls[0][:4], ["gh", "pr", "merge", "11700"])

    def test_fetch_bot_article_pr_still_reruns_05(self):
        pr = self._pr(headRefName="add-article-x",
                      author={"login": "app/omochairo-fetch-bot"})
        counts, _, rerun, _, _ = self._run(pr, "05-jules-auto-merge.yml")
        self.assertEqual(counts["rerun"], 1)
        rerun.assert_called_once_with("o/r", 3636)


def _ts(s):
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


def _run(created, conclusion, event="push", status="completed"):
    return {"createdAt": created, "conclusion": conclusion, "event": event, "status": status}


# 2026-12-06〜07 の実際の並び: 12:01 緑 → 22:56 赤 (#12675) → 00:46 緑 (#12707) → 08:05 緑
INCIDENT_RUNS = [
    _run("2026-12-07T08:05:00Z", "success"),
    _run("2026-12-07T00:46:01Z", "success"),
    _run("2026-12-06T22:56:22Z", "failure"),
    _run("2026-12-06T12:01:56Z", "success"),
    _run("2026-12-06T11:32:17Z", "success"),
]
INCIDENT_NOW = _ts("2026-12-07T08:10:00Z")


class MainRedWindowTests(unittest.TestCase):
    """main の unit-tests の run 履歴から赤の区間を出す (2026-12-07)。"""

    def _w(self, runs, now=INCIDENT_NOW):
        import recover_pending_pr_checks as m
        return m.main_red_window(runs, now)

    def test_incident_window_survives_later_green_runs(self):
        # 直した後に緑の run が続いていても、直前の赤の区間を返す
        self.assertEqual(self._w(INCIDENT_RUNS),
                         (_ts("2026-12-06T12:01:56Z"), _ts("2026-12-07T00:46:01Z")))

    def test_still_red_returns_none(self):
        self.assertIsNone(self._w([_run("2026-12-07T08:08:00Z", "failure")] + INCIDENT_RUNS))

    def test_no_red_in_history_returns_none(self):
        self.assertIsNone(self._w([r for r in INCIDENT_RUNS if r["conclusion"] == "success"]))

    def test_pull_request_cancelled_and_running_are_ignored(self):
        runs = [_run("2026-12-07T08:30:00Z", "failure", event="pull_request"),
                _run("2026-12-07T08:20:00Z", "cancelled"),
                _run("2026-12-07T08:25:00Z", None, status="in_progress")] + INCIDENT_RUNS
        self.assertEqual(self._w(runs)[1], _ts("2026-12-07T00:46:01Z"))

    def test_schedule_runs_count_as_main(self):
        runs = [_run("2026-12-07T09:00:00Z", "success", event="schedule"),
                _run("2026-12-07T08:00:00Z", "failure", event="schedule"),
                _run("2026-12-07T07:00:00Z", "success", event="schedule")]
        self.assertEqual(self._w(runs, _ts("2026-12-07T09:10:00Z")),
                         (_ts("2026-12-07T07:00:00Z"), _ts("2026-12-07T09:00:00Z")))

    def test_no_prior_green_uses_lookback(self):
        import recover_pending_pr_checks as m
        runs = [_run("2026-12-07T09:00:00Z", "success"),
                _run("2026-12-07T08:00:00Z", "failure"),
                _run("2026-12-07T07:00:00Z", "failure")]
        start, _ = self._w(runs, _ts("2026-12-07T09:10:00Z"))
        self.assertEqual(start, _ts("2026-12-07T07:00:00Z")
                         - dt.timedelta(hours=m.MAIN_RED_LOOKBACK_HOURS))

    def test_old_green_returns_none(self):
        self.assertIsNone(self._w(INCIDENT_RUNS, _ts("2026-12-10T00:00:00Z")))


class EvaluateMainRedRetriggerTests(unittest.TestCase):
    WINDOW = (_ts("2026-12-06T12:01:56Z"), _ts("2026-12-07T00:46:01Z"))

    def _eval(self, **kw):
        import recover_pending_pr_checks as m
        args = dict(failed_started_at=_ts("2026-12-06T18:13:00Z"), window=self.WINDOW,
                    auto_merge_armed=True, labels=[], mergeable="MERGEABLE")
        args.update(kw)
        return m.evaluate_main_red_retrigger(**args)

    def test_failure_inside_window_is_retriggered(self):
        self.assertEqual(self._eval(), "retrigger")

    def test_unknown_mergeable_is_retriggered(self):
        self.assertEqual(self._eval(mergeable="UNKNOWN"), "retrigger")

    def test_conflicting_is_left_alone(self):
        self.assertEqual(self._eval(mergeable="CONFLICTING"), "noop")

    def test_once_per_pr(self):
        import recover_pending_pr_checks as m
        self.assertEqual(self._eval(labels=[m.MAIN_RED_RETRIGGER_LABEL]), "noop")

    def test_failure_after_green_is_the_prs_own(self):
        self.assertEqual(self._eval(failed_started_at=_ts("2026-12-07T01:00:00Z")), "noop")

    def test_failure_before_window_is_not_touched(self):
        self.assertEqual(self._eval(failed_started_at=_ts("2026-12-06T11:00:00Z")), "noop")

    def test_without_auto_merge_is_not_touched(self):
        # 人・エージェントが push 途中のブランチに merge コミットを足さない
        self.assertEqual(self._eval(auto_merge_armed=False), "noop")

    def test_no_window_or_no_failure(self):
        self.assertEqual(self._eval(window=None), "noop")
        self.assertEqual(self._eval(failed_started_at=None), "noop")


class FailedUnitTestsStartedAtTests(unittest.TestCase):
    def _f(self, rollup):
        import recover_pending_pr_checks as m
        return m.failed_unit_tests_started_at(rollup)

    def test_latest_failure_time(self):
        self.assertEqual(self._f([
            {"name": "unit-tests", "conclusion": "FAILURE", "startedAt": "2026-12-06T18:00:00Z"},
            {"name": "unit-tests", "conclusion": "FAILURE", "startedAt": "2026-12-06T19:00:00Z"},
            {"name": "validate", "conclusion": "SUCCESS", "startedAt": "2026-12-06T20:00:00Z"},
        ]), _ts("2026-12-06T19:00:00Z"))

    def test_rerun_success_or_running_means_nothing_to_do(self):
        old = {"name": "unit-tests", "conclusion": "FAILURE", "startedAt": "2026-12-06T18:00:00Z"}
        self.assertIsNone(self._f([old, {"name": "unit-tests", "conclusion": "SUCCESS",
                                         "startedAt": "2026-12-07T01:00:00Z"}]))
        self.assertIsNone(self._f([old, {"name": "unit-tests", "conclusion": None,
                                         "status": "IN_PROGRESS"}]))

    def test_no_unit_tests_check(self):
        self.assertIsNone(self._f([{"name": "validate", "conclusion": "FAILURE"}]))


class AnnotateUnitTestsConclusionsTests(unittest.TestCase):
    def test_workflow_failure_from_another_job_is_not_red(self):
        # 44 の k8-py38-imports / main-red-alert だけが落ちた run は、unit-tests は緑
        import recover_pending_pr_checks as m
        runs = [dict(r, databaseId=i) for i, r in enumerate(INCIDENT_RUNS)]
        out = m.annotate_unit_tests_conclusions("o/r", runs, fetch=lambda rid: "success")
        self.assertIsNone(m.main_red_window(out, INCIDENT_NOW))

    def test_all_green_history_does_not_fetch_jobs(self):
        import recover_pending_pr_checks as m
        fetch = mock.Mock()
        runs = [r for r in INCIDENT_RUNS if r["conclusion"] == "success"]
        self.assertEqual(m.annotate_unit_tests_conclusions("o/r", runs, fetch=fetch), runs)
        fetch.assert_not_called()

    def test_timed_out_counts_as_red(self):
        import recover_pending_pr_checks as m
        runs = [_run("2026-12-07T09:00:00Z", "success"),
                _run("2026-12-07T08:00:00Z", "timed_out"),
                _run("2026-12-07T07:00:00Z", "success")]
        self.assertIsNotNone(m.main_red_window(runs, _ts("2026-12-07T09:10:00Z")))


class RecoverMainRedIoTests(unittest.TestCase):
    """I/O 層: ラベル → update-branch の順・dry-run・安い条件での打ち切り。"""

    def _pr(self, number=7, started="2026-12-06T18:13:00Z", conclusion="FAILURE", **kw):
        pr = {"number": number, "headRefName": "add-article-x", "headRefOid": "a" * 40,
              "statusCheckRollup": [
                  {"name": "validate", "conclusion": "SUCCESS", "startedAt": started},
                  {"name": "unit-tests", "conclusion": conclusion, "startedAt": started}],
              "labels": [], "mergeable": "MERGEABLE", "autoMergeRequest": {"x": 1}}
        pr.update(kw)
        return pr

    def _run(self, prs, dry_run=False, update_side_effect=None, label_side_effect=None):
        import recover_pending_pr_checks as m
        calls = []
        with mock.patch.object(m, "fetch_main_unit_test_runs",
                               return_value=INCIDENT_RUNS) as fetch, \
                mock.patch.object(m, "annotate_unit_tests_conclusions",
                                  side_effect=lambda repo, runs: runs), \
                mock.patch.object(m, "ensure_label_exists"), \
                mock.patch.object(m, "emit_warning_annotation"), \
                mock.patch.object(m, "update_pr_branch",
                                  side_effect=update_side_effect
                                  or (lambda r, n, s: calls.append(("update", n, s)))), \
                mock.patch.object(m, "mark_main_red_retriggered",
                                  side_effect=label_side_effect
                                  or (lambda r, n: calls.append(("label", n)))):
            counts = m.recover_main_red_failures("o/r", prs, INCIDENT_NOW, dry_run)
        return counts, calls, fetch

    def test_labels_then_updates_branch(self):
        counts, calls, _ = self._run([self._pr()])
        self.assertEqual(counts, {"retriggered": 1, "failed": 0})
        self.assertEqual(calls, [("label", 7), ("update", 7, "a" * 40)])

    def test_dry_run_changes_nothing(self):
        counts, calls, _ = self._run([self._pr()], dry_run=True)
        self.assertEqual(counts["retriggered"], 1)
        self.assertEqual(calls, [])

    def test_no_failed_unit_tests_does_not_fetch_runs(self):
        counts, calls, fetch = self._run([self._pr(conclusion="SUCCESS")])
        fetch.assert_not_called()
        self.assertEqual(counts["retriggered"], 0)

    def test_failed_pr_without_auto_merge_does_not_fetch_runs(self):
        counts, calls, fetch = self._run([self._pr(autoMergeRequest=None)])
        fetch.assert_not_called()

    def test_update_failure_does_not_stop_the_rest(self):
        import subprocess

        def upd(repo, n, sha):
            if n == 7:
                raise subprocess.CalledProcessError(1, "gh", stderr="422 no new commits")

        counts, calls, _ = self._run([self._pr(7), self._pr(8)], update_side_effect=upd)
        self.assertEqual(counts, {"retriggered": 1, "failed": 1})
        self.assertEqual(calls, [("label", 7), ("label", 8)])

    def test_label_failure_does_not_stop_the_rest(self):
        import subprocess
        done = []

        def lab(repo, n):
            if n == 7:
                raise subprocess.CalledProcessError(1, "gh", stderr="502")
            done.append(n)

        counts, calls, _ = self._run([self._pr(7), self._pr(8)], label_side_effect=lab)
        self.assertEqual(counts, {"retriggered": 1, "failed": 1})
        self.assertEqual(done, [8])
        self.assertEqual(calls, [("update", 8, "a" * 40)])

    def test_cap_limits_updates_per_run(self):
        import recover_pending_pr_checks as m
        prs = [self._pr(n) for n in range(1, m.MAIN_RED_MAX_RETRIGGERS + 6)]
        counts, calls, _ = self._run(prs)
        self.assertEqual(counts["retriggered"], m.MAIN_RED_MAX_RETRIGGERS)


class RecoverSetupFailuresTests(unittest.TestCase):
    """#13563: checkout の通信エラーで検査前に落ちた required check を 1 回だけ再実行する。"""

    NOW = _ts("2026-12-19T03:00:00Z")

    def _check(self, name, conclusion, job=11, started="2026-12-18T20:00:50Z"):
        return {"name": name, "conclusion": conclusion, "startedAt": started,
                "detailsUrl": f"https://github.com/o/r/actions/runs/99/job/{job}"}

    def _pr(self, *checks, number=7):
        return {"number": number, "statusCheckRollup": list(checks)}

    def _job(self, failed="Run actions/checkout@v7", attempt=1, conclusion="failure"):
        steps = [{"name": "Set up job", "conclusion": "success"}]
        if failed:
            steps.append({"name": failed, "conclusion": "failure"})
        steps.append({"name": "Run quality gate (strict, changed only)",
                      "conclusion": "skipped"})
        return {"name": "validate", "run_id": 99, "run_attempt": attempt,
                "conclusion": conclusion, "steps": steps}

    def _run(self, prs, job=None, dry_run=False, rerun_error=None, **kw):
        import recover_pending_pr_checks as m
        with mock.patch.object(m, "fetch_job", return_value=job or self._job()) as fetch, \
                mock.patch.object(m, "rerun_failed_jobs", side_effect=rerun_error) as rerun, \
                mock.patch.object(m, "emit_warning_annotation"):
            counts = m.recover_setup_failures("o/r", prs, self.NOW, dry_run, **kw)
        return counts, fetch, rerun

    def _failed_pr(self, **kw):
        return self._pr(self._check("validate", "FAILURE"),
                        self._check("unit-tests", "SUCCESS", job=12), **kw)

    def test_checkout_failure_is_rerun(self):
        counts, fetch, rerun = self._run([self._failed_pr()])
        self.assertEqual(counts, {"rerun": 1, "exhausted": 0, "failed": 0})
        fetch.assert_called_once_with("o/r", 11)
        rerun.assert_called_once_with("o/r", 99)

    def test_real_check_failure_is_not_rerun(self):
        for step in ("Run quality gate (strict, changed only)", "Run unit tests",
                     "Validate against article.schema.json",
                     "Check for deletions outside data/articles/ (#6793)"):
            counts, _, rerun = self._run([self._failed_pr()], job=self._job(failed=step))
            rerun.assert_not_called()
            self.assertEqual(counts["rerun"], 0, step)

    def test_lost_runner_is_rerun(self):
        _, _, rerun = self._run([self._failed_pr()], job=self._job(failed=None))
        rerun.assert_called_once()

    def test_second_failure_goes_to_human(self):
        counts, _, rerun = self._run([self._failed_pr()], job=self._job(attempt=2))
        rerun.assert_not_called()
        self.assertEqual(counts["exhausted"], 1)

    def test_already_rerunning_or_green_is_not_fetched(self):
        for other in ("SUCCESS", ""):
            _, fetch, _ = self._run([self._pr(
                self._check("validate", "FAILURE"), self._check("validate", other))])
            fetch.assert_not_called()

    def test_non_required_check_is_ignored(self):
        _, fetch, _ = self._run([self._pr(self._check("k8-py38-imports", "FAILURE"))])
        fetch.assert_not_called()

    def test_too_old_run_and_skipped_pr_are_ignored(self):
        old = self._pr(self._check("validate", "FAILURE", started="2026-11-01T00:00:00Z"))
        _, fetch, _ = self._run([old])
        fetch.assert_not_called()
        _, fetch, _ = self._run([self._failed_pr()], skip={7})
        fetch.assert_not_called()

    def test_dry_run_does_not_rerun(self):
        counts, _, rerun = self._run([self._failed_pr()], dry_run=True)
        rerun.assert_not_called()
        self.assertEqual(counts["rerun"], 1)

    def test_rerun_error_does_not_stop_the_rest(self):
        import subprocess
        counts, _, rerun = self._run(
            [self._failed_pr(number=7), self._failed_pr(number=8)],
            rerun_error=[subprocess.CalledProcessError(1, "gh", stderr="502"), None])
        self.assertEqual(counts, {"rerun": 1, "exhausted": 0, "failed": 1})
        self.assertEqual(rerun.call_count, 2)


if __name__ == "__main__":
    unittest.main()
