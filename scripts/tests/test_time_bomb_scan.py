"""time_bomb_scan.py: 時計を進めて落ちたテストの拾い方と本文。"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import time_bomb_scan as T  # noqa: E402

OUT = """\
..F..
=========================== short test summary info ===========================
FAILED scripts/tests/test_a.py::A::test_x - AssertionError: 7480 != 1
ERROR scripts/tests/test_b.py::test_y - RuntimeError
FAILED scripts/tests/test_a.py::A::test_x - AssertionError: 7480 != 1
2 failed, 7363 passed in 59.07s
"""


class ParseFailedTests(unittest.TestCase):
    def test_collects_failed_and_error_once_in_order(self):
        self.assertEqual(T.parse_failed(OUT), ["scripts/tests/test_a.py::A::test_x",
                                               "scripts/tests/test_b.py::test_y"])

    def test_parametrize_id_with_spaces(self):
        self.assertEqual(T.parse_failed("FAILED scripts/tests/t.py::test_x[a b] - boom\n"),
                         ["scripts/tests/t.py::test_x[a b]"])

    def test_all_passed_is_empty(self):
        self.assertEqual(T.parse_failed("7365 passed in 63.99s\n"), [])


class RenderBodyTests(unittest.TestCase):
    def test_each_test_is_listed_at_the_first_offset_it_fails(self):
        body = T.render_body({"+8d": ["t1"], "+30d": ["t1", "t2"], "+90d": ["t1", "t2"]})
        self.assertIn("| +8d | `t1` |", body)
        self.assertIn("| +30d | `t2` |", body)
        self.assertNotIn("| +90d |", body)


class MainTests(unittest.TestCase):
    def _proc(self, rc, out=""):
        return mock.Mock(returncode=rc, stdout=out)

    def _main(self, results, tmp):
        body = os.path.join(tmp, "body.md")
        with mock.patch.object(T.os.path, "exists", return_value=True), \
                mock.patch.object(T, "run_pytest", side_effect=results), \
                mock.patch("builtins.print") as pr:
            rc = T.main(["--body-out", body])
        return rc, pr.call_args_list[-1].args[0], body

    def test_baseline_failure_skips(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            rc, last, body = self._main([self._proc(1, OUT)], d)
            self.assertEqual((rc, last), (0, "skipped"))
            self.assertFalse(os.path.exists(body))

    def test_failure_at_an_offset(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            rc, last, body = self._main(
                [self._proc(0), self._proc(0, "1 passed"), self._proc(1, OUT),
                 self._proc(1, OUT)], d)
            self.assertEqual(last, "failure")
            with open(body, encoding="utf-8") as f:
                self.assertIn("| +30d |", f.read())

    def test_nonzero_without_names_is_not_success(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            rc, last, _ = self._main(
                [self._proc(0), self._proc(0), self._proc(0), self._proc(4, "collect error")], d)
            self.assertEqual(last, "failure")

    def test_timeout_at_an_offset_is_failure(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            rc, last, body = self._main(
                [self._proc(0), self._proc(0), self._proc(T.TIMEOUT_RC, "(timed out)"),
                 self._proc(0)], d)
            self.assertEqual(last, "failure")
            with open(body, encoding="utf-8") as f:
                self.assertIn("timed out", f.read())

    def test_baseline_timeout_makes_the_run_red(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            body = os.path.join(d, "body.md")
            with mock.patch.object(T.os.path, "exists", return_value=True), \
                    mock.patch.object(T, "run_pytest",
                                      return_value=self._proc(T.TIMEOUT_RC, "")), \
                    mock.patch("builtins.print"):
                self.assertEqual(T.main(["--body-out", body]), 3)

    def test_run_pytest_turns_timeout_into_a_result(self):
        import subprocess
        with mock.patch.object(T.subprocess, "run",
                               side_effect=subprocess.TimeoutExpired("pytest", 1, output="..x")):
            res = T.run_pytest("+8d")
        self.assertEqual(res.returncode, T.TIMEOUT_RC)
        self.assertIn("timed out", res.stdout)

    def test_run_pytest_timeout_with_bytes_or_none_output(self):
        import subprocess
        for out in (b"..x", None):
            with mock.patch.object(T.subprocess, "run",
                                   side_effect=subprocess.TimeoutExpired("pytest", 1, output=out)):
                res = T.run_pytest("+8d")
            self.assertEqual(res.returncode, T.TIMEOUT_RC)
            self.assertIn("timed out", res.stdout)

    def test_all_pass_is_success(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            rc, last, _ = self._main([self._proc(0)] * 4, d)
            self.assertEqual(last, "success")


if __name__ == "__main__":
    unittest.main()
