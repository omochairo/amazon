"""ci_alert_issue.py: マーカー付き issue 1 件で CI の異常を知らせ、直ったら閉じる。"""
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import ci_alert_issue as C  # noqa: E402


class DecideTests(unittest.TestCase):
    def test_failure_creates_only_when_none_open(self):
        self.assertEqual(C.decide("failure", []), ("create", []))
        self.assertEqual(C.decide("failure", [5]), ("noop", [5]))

    def test_success_closes_open_issue(self):
        # 重複して開いていても全部閉じる
        self.assertEqual(C.decide("success", [5, 9]), ("close", [5, 9]))
        self.assertEqual(C.decide("success", []), ("noop", []))

    def test_cancelled_and_skipped_do_nothing(self):
        self.assertEqual(C.decide("cancelled", [5]), ("noop", []))
        self.assertEqual(C.decide("skipped", []), ("noop", []))


class MainTests(unittest.TestCase):
    MARKER = "main-unit-tests-red"

    def _run(self, status, issues, extra=()):
        calls = []

        def gh(args):
            calls.append(args)
            if args[:2] == ["issue", "list"]:
                return json.dumps(issues)
            return "https://example/1\n"

        with mock.patch.object(C, "_gh", side_effect=gh):
            rc = C.main(["--repo", "o/r", "--marker", self.MARKER, "--status", status,
                         "--title", "t", "--body", "b", "--run-url", "https://run/1",
                         *extra])
        return rc, calls

    def test_failure_creates_issue_with_marker_and_run_url(self):
        rc, calls = self._run("failure", [])
        self.assertEqual(rc, 0)
        create = calls[1]
        self.assertEqual(create[:2], ["issue", "create"])
        body = create[create.index("--body") + 1]
        self.assertIn("<!-- main-unit-tests-red -->", body)
        self.assertIn("https://run/1", body)

    def test_mention_without_marker_is_not_adopted(self):
        # レーン名に言及しただけの issue を自分のものとして扱わない (#6622)
        rc, calls = self._run("success", [{"number": 3, "body": "main-unit-tests-red の話"}])
        self.assertEqual([c[:2] for c in calls], [["issue", "list"]])

    def test_success_closes_marker_issue(self):
        rc, calls = self._run("success",
                              [{"number": 3, "body": "x <!-- main-unit-tests-red -->"}])
        self.assertEqual(calls[1][:3], ["issue", "close", "3"])

    def test_repeated_failure_does_not_comment_or_create(self):
        rc, calls = self._run("failure",
                              [{"number": 3, "body": "x <!-- main-unit-tests-red -->"}])
        self.assertEqual(len(calls), 1)

    def test_body_file_is_used(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            f = os.path.join(d, "b.md")
            with open(f, "w", encoding="utf-8") as fh:
                fh.write("| +8d | `t1` |")
            rc, calls = self._run("failure", [], extra=("--body-file", f))
        body = calls[1][calls[1].index("--body") + 1]
        self.assertIn("| +8d | `t1` |", body)

    def test_missing_title_refuses_to_create(self):
        calls = []
        with mock.patch.object(C, "_gh", side_effect=lambda a: calls.append(a) or "[]"):
            rc = C.main(["--repo", "o/r", "--marker", self.MARKER, "--status", "failure"])
        self.assertEqual(rc, 2)
        self.assertEqual(len(calls), 1)

    def test_dry_run_only_reads(self):
        rc, calls = self._run("failure", [], extra=("--dry-run",))
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
