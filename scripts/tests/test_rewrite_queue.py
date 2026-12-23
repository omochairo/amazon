"""Invariant tests for rewrite_queue.py (Issue #2711).

The bug being prevented: idle-fill deleted the body to request a rewrite, so a
silently-failed regeneration left the page 404 (~338 bodies lost). The redesign
decouples "covered" from "needs rewrite" via a marker, and only ever deletes the
old body AFTER a newer one exists. These tests pin the load-bearing invariants:

* FAILED regeneration (no newer body) -> old body is NEVER removed, ASIN stays
  eligible for a retry.
* SUCCESSFUL regeneration (newer body landed) -> old body + marker are removed,
  ASIN drops out of the eligible set (no infinite re-pick).
"""
from __future__ import annotations

import contextlib
import datetime as dt
import io
import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

THIS_DIR = os.path.dirname(os.path.abspath(__file__))
SCRIPTS_DIR = os.path.dirname(THIS_DIR)
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import rewrite_queue as rq  # noqa: E402

ASIN = "B00I7JXEEA"


def _touch(path: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("{}")


class MarkerIoTest(unittest.TestCase):
    def test_write_keeps_original_timestamp_on_rewrite(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            rq.write_marker(ASIN, "2026-05-01-" + ASIN, d, requested_at="2026-05-01T00:00:00Z")
            rq.write_marker(ASIN, "2026-05-01-" + ASIN, d)  # idempotent retry
            with open(rq.marker_path(ASIN, d), encoding="utf-8") as f:
                self.assertEqual(json.load(f)["requested_at"], "2026-05-01T00:00:00Z")

    def test_rejects_bad_asin(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(ValueError):
                rq.write_marker("not-an-asin", "x", d)

    def test_newest_body_slug(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            _touch(os.path.join(d, f"2026-05-01-{ASIN}.json"))
            _touch(os.path.join(d, f"2026-05-09-{ASIN}.json"))
            _touch(os.path.join(d, f"2026-05-09-{ASIN}.quality.json"))  # sidecar ignored
            self.assertEqual(rq.newest_body_slug(ASIN, d), f"2026-05-09-{ASIN}")
            self.assertIsNone(rq.newest_body_slug("B0EMPTY0000", d))


class FailedRegenInvariantTest(unittest.TestCase):
    """No newer body -> body is kept and ASIN stays eligible (retry)."""

    def test_body_survives_and_stays_eligible(self) -> None:
        with tempfile.TemporaryDirectory() as base:
            articles = os.path.join(base, "articles")
            queue = os.path.join(base, "queue")
            old_slug = f"2026-05-01-{ASIN}"
            old_body = os.path.join(articles, f"{old_slug}.json")
            _touch(old_body)
            rq.write_marker(ASIN, old_slug, queue)
            # cleanup must NOT touch the body (no replacement exists yet).
            files, markers = rq.cleanup_completed(articles, queue)
            self.assertEqual((files, markers), (0, 0))
            self.assertTrue(os.path.exists(old_body), "body must never be lost")
            self.assertTrue(os.path.exists(rq.marker_path(ASIN, queue)))
            # Still eligible so 03-invoke-jules retries it.
            self.assertIn(ASIN, rq.eligible_rewrite_asins(articles, queue))


class SuccessfulRegenInvariantTest(unittest.TestCase):
    """Newer body landed -> swap: old body + marker removed, ASIN drops out."""

    def test_swap_removes_old_and_clears_eligibility(self) -> None:
        with tempfile.TemporaryDirectory() as base:
            articles = os.path.join(base, "articles")
            queue = os.path.join(base, "queue")
            old_slug = f"2026-05-01-{ASIN}"
            new_slug = f"2026-05-20-{ASIN}"
            old_body = os.path.join(articles, f"{old_slug}.json")
            new_body = os.path.join(articles, f"{new_slug}.json")
            _touch(old_body)
            rq.write_marker(ASIN, old_slug, queue)
            # Replacement lands (Jules PR merged).
            _touch(new_body)
            # Already NOT eligible once the newer body exists (self-healing,
            # even before cleanup runs) -> no infinite re-pick.
            self.assertNotIn(ASIN, rq.eligible_rewrite_asins(articles, queue))
            ledger = os.path.join(base, "analytics", "rewrite_ledger.jsonl")
            files, markers = rq.cleanup_completed(articles, queue, ledger)
            self.assertEqual(markers, 1)
            self.assertGreaterEqual(files, 1)
            self.assertFalse(os.path.exists(old_body))
            self.assertTrue(os.path.exists(new_body), "replacement must survive")
            self.assertFalse(os.path.exists(rq.marker_path(ASIN, queue)))


class EmptyOldSlugMarkerTest(unittest.TestCase):
    """本体が無い時点で書かれたマーカー (old_slug="") は、本体が着地したら
    cleanup で消える (apply_rewrite_targets.write_markers の docstring の約束)。"""

    def test_marker_without_old_slug_is_cleared_once_body_lands(self) -> None:
        with tempfile.TemporaryDirectory() as base:
            articles = os.path.join(base, "articles")
            queue = os.path.join(base, "queue")
            ledger = os.path.join(base, "analytics", "rewrite_ledger.jsonl")
            rq.write_marker(ASIN, "", queue)

            # 本体がまだ無いうちは残す
            self.assertEqual(rq.cleanup_completed(articles, queue, ledger), (0, 0))
            self.assertTrue(os.path.exists(rq.marker_path(ASIN, queue)))

            body = os.path.join(articles, f"2026-05-20-{ASIN}.json")
            _touch(body)
            self.assertEqual(rq.cleanup_completed(articles, queue, ledger), (0, 1))
            self.assertFalse(os.path.exists(rq.marker_path(ASIN, queue)))
            self.assertTrue(os.path.exists(body), "the only body must survive")
            # リライトではないので ledger には書かない
            self.assertFalse(os.path.exists(ledger))


class RewriteLedgerTest(unittest.TestCase):
    """amazon-navi-brain#39 Step 0-a: cleanup_completed must record the
    old_slug -> new_slug swap so audit_uniqueness can tell "rewritten" apart
    from "brand new" even after the old slug is gone.
    """

    def test_cleanup_appends_ledger_row(self) -> None:
        with tempfile.TemporaryDirectory() as base:
            articles = os.path.join(base, "articles")
            queue = os.path.join(base, "queue")
            ledger = os.path.join(base, "analytics", "rewrite_ledger.jsonl")
            old_slug = f"2026-05-01-{ASIN}"
            new_slug = f"2026-05-20-{ASIN}"
            _touch(os.path.join(articles, f"{old_slug}.json"))
            rq.write_marker(ASIN, old_slug, queue)
            _touch(os.path.join(articles, f"{new_slug}.json"))

            rq.cleanup_completed(articles, queue, ledger)

            self.assertTrue(os.path.exists(ledger))
            with open(ledger, encoding="utf-8") as f:
                rows = [json.loads(line) for line in f if line.strip()]
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["asin"], ASIN)
            self.assertEqual(rows[0]["old_slug"], old_slug)
            self.assertEqual(rows[0]["new_slug"], new_slug)
            self.assertEqual(rows[0]["source"], "cleanup")

    def test_failed_regen_does_not_write_ledger(self) -> None:
        with tempfile.TemporaryDirectory() as base:
            articles = os.path.join(base, "articles")
            queue = os.path.join(base, "queue")
            ledger = os.path.join(base, "analytics", "rewrite_ledger.jsonl")
            old_slug = f"2026-05-01-{ASIN}"
            _touch(os.path.join(articles, f"{old_slug}.json"))
            rq.write_marker(ASIN, old_slug, queue)

            rq.cleanup_completed(articles, queue, ledger)

            self.assertFalse(os.path.exists(ledger), "no swap happened; nothing to record")

    def test_append_ledger_is_append_only(self) -> None:
        with tempfile.TemporaryDirectory() as base:
            ledger = os.path.join(base, "rewrite_ledger.jsonl")
            rq.append_ledger([{"asin": ASIN, "old_slug": "a", "new_slug": "b",
                                "completed_at": "t1", "source": "cleanup"}], ledger)
            rq.append_ledger([{"asin": ASIN, "old_slug": "b", "new_slug": "c",
                                "completed_at": "t2", "source": "cleanup"}], ledger)
            with open(ledger, encoding="utf-8") as f:
                rows = [json.loads(line) for line in f if line.strip()]
            self.assertEqual(len(rows), 2, "append_ledger must not dedupe/overwrite")


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------------------
# #5490: 生成側が defer するマーカーの取り下げ
# ---------------------------------------------------------------------------

class WithdrawDeferredTest(unittest.TestCase):
    """`cleanup_completed` は新しい本体が着地したときだけ消すので、**生成されようが
    無い ASIN のマーカーは永久に残る**。実測 (2026-08-18) で 11 件が band=zero のまま
    滞留し、最古は 56 日だった。
    """

    def _queue(self, tmp: str, *asins: str) -> str:
        qdir = os.path.join(tmp, "queue")
        for a in asins:
            rq.write_marker(a, f"2026-05-01-{a}", qdir)
        return qdir

    def test_withdraws_only_deferred_markers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            qdir = self._queue(tmp, "B0AAAAAAAA", "B0BBBBBBBB")
            with mock.patch.object(rq, "sources_exhausted", lambda a: a == "B0AAAAAAAA"):
                withdrawn = rq.withdraw_deferred(qdir)
            self.assertEqual(withdrawn, ["B0AAAAAAAA"])
            self.assertFalse(os.path.exists(rq.marker_path("B0AAAAAAAA", qdir)))
            self.assertTrue(os.path.exists(rq.marker_path("B0BBBBBBBB", qdir)))

    def test_withdrawing_does_not_touch_article_bodies(self) -> None:
        """取り下げても本体は消さない。

        リライトを諦めるだけで記事は今のまま配信され続ける。旧本体を消してよいのは
        置き換えが着地したときだけ、という #2711 の不変条件を壊さないこと。
        """
        with tempfile.TemporaryDirectory() as tmp:
            qdir = self._queue(tmp, "B0AAAAAAAA")
            adir = os.path.join(tmp, "articles")
            os.makedirs(adir)
            body = os.path.join(adir, "2026-05-01-B0AAAAAAAA.json")
            with open(body, "w", encoding="utf-8") as f:
                f.write("{}")
            with mock.patch.object(rq, "sources_exhausted", lambda a: True):
                rq.withdraw_deferred(qdir)
            self.assertTrue(os.path.exists(body), "本体が消えてはいけない")

    def test_nothing_to_withdraw_is_a_noop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            qdir = self._queue(tmp, "B0AAAAAAAA")
            with mock.patch.object(rq, "sources_exhausted", lambda a: False):
                self.assertEqual(rq.withdraw_deferred(qdir), [])
            self.assertTrue(os.path.exists(rq.marker_path("B0AAAAAAAA", qdir)))

    def test_waiting_for_sources_is_not_withdrawn(self) -> None:
        """#9199: 収集前で非販売ソースを待っているマーカーは取り下げない。

        取り下げると 34-third-party-sources の収集対象からも外れ、永久に揃わない。
        収集を試しても揃わなかったものだけ取り下げる。
        """
        with tempfile.TemporaryDirectory() as tmp:
            base = os.path.join(tmp, "per_asin")
            # 生成に回るには非販売 2 サイトが要る (navi-brain#92。B0BBBBBBBB は 1 サイトで待ち)
            for a, hosts in (("B0AAAAAAAA", None), ("B0BBBBBBBB", 1), ("B0CCCCCCCC", 4)):
                d = os.path.join(base, a)
                os.makedirs(d)
                with open(os.path.join(d, "news.json"), "w", encoding="utf-8") as f:
                    f.write("[]")
                with open(os.path.join(d, "youtube.json"), "w", encoding="utf-8") as f:
                    json.dump([{"title": "t", "url": "https://youtube.com/watch?v=1"}], f)
                if hosts is not None:
                    with open(os.path.join(d, "third_party_sources.json"), "w",
                              encoding="utf-8") as f:
                        json.dump({"sources": [{"url": f"https://h{i}.example/x"}
                                               for i in range(hosts)]}, f)
            qdir = self._queue(tmp, "B0AAAAAAAA", "B0BBBBBBBB", "B0CCCCCCCC")
            import score_per_asin_info as sc
            real_score = sc.score_asin
            with mock.patch.object(sc, "score_asin",
                                   lambda a: real_score(a, pathlib.Path(base))):
                self.assertFalse(rq.is_generatable("B0AAAAAAAA"))  # 待ち (未収集)
                self.assertFalse(rq.is_generatable("B0BBBBBBBB"))  # 収集済みでも 1 host
                self.assertTrue(rq.is_generatable("B0CCCCCCCC"))
                withdrawn = rq.withdraw_deferred(qdir)
            self.assertEqual(withdrawn, ["B0BBBBBBBB"])

    def test_is_generatable_is_permissive_when_scoring_fails(self) -> None:
        """判定できないことを理由に候補を減らさない (生成側の defer が独立に効く)。"""
        with mock.patch.dict("sys.modules", {"score_per_asin_info": None}):
            self.assertTrue(rq.is_generatable("B0AAAAAAAA"))


class BacklogExcludesCoolingTest(unittest.TestCase):
    """12 の待ち行列上限は、03 が #9239 で pick しないマーカーを数えない。

    実測 (2026-11-07): マーカー 12 件 = 上限のうち 9 件が close 後の冷却中で、
    12 は積まず 03 はリライト候補 0 件のまま止まった。
    """

    COOL = "B0COOL0001"
    STUCK = "B0STUCK001"
    READY = "B0READY001"

    def _setup(self, d: str) -> tuple[str, str, str]:
        articles = os.path.join(d, "articles")
        queue = os.path.join(d, "queue")
        for a in (self.COOL, self.STUCK, self.READY):
            _touch(os.path.join(articles, f"2026-06-01-{a}.json"))
            rq.write_marker(a, f"2026-06-01-{a}", queue, requested_at="2026-10-01T00:00:00Z")
        closed = os.path.join(d, "closed.json")
        rows = [
            {"title": f"feat: add article for {self.COOL}", "closedAt": "2026-11-01T00:00:00Z"},
            {"title": f"feat: add article for {self.STUCK}", "closedAt": "2026-10-20T00:00:00Z"},
            {"title": f"feat: add article for {self.STUCK}", "closedAt": "2026-11-02T00:00:00Z"},
        ]
        with open(closed, "w", encoding="utf-8") as f:
            json.dump(rows, f)
        return articles, queue, closed

    def test_cooling_and_stuck_markers_do_not_fill_the_cap(self) -> None:
        import datetime as dt

        now = dt.datetime(2026, 11, 7, tzinfo=dt.timezone.utc)
        with tempfile.TemporaryDirectory() as d:
            articles, queue, closed = self._setup(d)
            self.assertEqual(len(rq.eligible_rewrite_asins(articles, queue)), 3)
            self.assertEqual(rq.backlog_asins(articles, queue, closed, now=now), {self.READY})
            self.assertEqual(rq.cooling_asins(closed, now=now), {self.COOL, self.STUCK})

    def test_cooldown_over_counts_again(self) -> None:
        import datetime as dt

        # COOL は最後の close から 14 日経過。STUCK は 1 回目の close (10-20) が 30 日の
        # 窓から出て 1 回扱いになり、最後の close (11-02) からも 14 日経過で戻る。
        later = dt.datetime(2026, 11, 20, tzinfo=dt.timezone.utc)
        with tempfile.TemporaryDirectory() as d:
            articles, queue, closed = self._setup(d)
            self.assertEqual(
                rq.backlog_asins(articles, queue, closed, now=later),
                {self.COOL, self.STUCK, self.READY},
            )

    def test_missing_or_broken_closed_list_counts_every_marker(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            articles, queue, _ = self._setup(d)
            with mock.patch.dict(os.environ, {"CLOSED_ARTICLE_PRS": ""}):
                self.assertEqual(len(rq.backlog_asins(articles, queue)), 3)
            broken = os.path.join(d, "broken.json")
            with open(broken, "w", encoding="utf-8") as f:
                f.write("{not json")
            self.assertEqual(len(rq.backlog_asins(articles, queue, broken)), 3)

    def test_pick_exclusions_do_not_fill_the_cap(self) -> None:
        """#11311: FAILED 続き・blocklist・退避中・ジャンル不一致のマーカーも数えない。"""
        import datetime as dt

        now = dt.datetime(2026, 11, 7, tzinfo=dt.timezone.utc)
        fail, block, quar, genre = "B0FAIL0001", "B0BLOCK001", "B0QUAR0001", "B0GENRE001"
        with tempfile.TemporaryDirectory() as d:
            articles, queue, closed = self._setup(d)
            for a in (fail, block, quar, genre):
                _touch(os.path.join(articles, f"2026-06-01-{a}.json"))
                rq.write_marker(a, f"2026-06-01-{a}", queue, requested_at="2026-10-01T00:00:00Z")
            sessions = os.path.join(d, "sessions.json")
            with open(sessions, "w", encoding="utf-8") as f:
                json.dump([{"title": f"[wf03] {fail}", "state": "FAILED",
                            "createTime": f"2026-11-06T0{h}:00:00Z"} for h in range(3)], f)
            blocklist = os.path.join(d, "blocklist.json")
            with open(blocklist, "w", encoding="utf-8") as f:
                json.dump({"blocked": [{"asin": block}]}, f)
            quarantine = os.path.join(d, "quarantine.json")
            with open(quarantine, "w", encoding="utf-8") as f:
                json.dump({"candidates": [{"asin": quar}]}, f)
            paths = {"sessions_path": sessions, "blocklist_path": blocklist,
                     "quarantine_path": quarantine, "per_asin_root": os.path.join(d, "per_asin")}
            import genre_gate

            with mock.patch.object(genre_gate, "is_flagged_snapshot",
                                   side_effect=lambda root, a: a == genre):
                got = rq.backlog_asins(articles, queue, closed, now=now,
                                       pick_exclusion_paths=paths)
            self.assertEqual(got, {self.READY})

    def test_listed_pick_exclusions_reads_each_source_independently(self) -> None:
        """12 の選定側に渡す一覧。1 つが壊れていても他は効く。ジャンルは含めない。"""
        import datetime as dt

        now = dt.datetime(2026, 11, 7, tzinfo=dt.timezone.utc)
        with tempfile.TemporaryDirectory() as d:
            broken = os.path.join(d, "broken.json")
            with open(broken, "w", encoding="utf-8") as f:
                f.write("{not json")
            quarantine = os.path.join(d, "q.json")
            with open(quarantine, "w", encoding="utf-8") as f:
                json.dump({"candidates": [{"asin": "B0QUAR0001"}]}, f)
            with contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                got = rq.listed_pick_exclusions(now, sessions_path=broken,
                                                blocklist_path=broken,
                                                quarantine_path=quarantine)
            self.assertEqual(got, {"B0QUAR0001"})

    def test_pick_exclusions_fail_open(self) -> None:
        """読めない・無いときは除かない (上限は緩まない側に倒す)。"""
        import datetime as dt

        now = dt.datetime(2026, 11, 7, tzinfo=dt.timezone.utc)
        with tempfile.TemporaryDirectory() as d:
            articles, queue, closed = self._setup(d)
            broken = os.path.join(d, "broken.json")
            with open(broken, "w", encoding="utf-8") as f:
                f.write("{not json")
            paths = {"sessions_path": broken, "blocklist_path": broken,
                     "quarantine_path": os.path.join(d, "missing.json"),
                     "per_asin_root": os.path.join(d, "per_asin")}
            self.assertEqual(
                rq.backlog_asins(articles, queue, closed, now=now, pick_exclusion_paths=paths),
                {self.READY})

    def test_cli_backlog_count_stays_numeric_under_actions_warnings(self) -> None:
        """article_pick は GITHUB_ACTIONS 下で ::warning:: を標準出力に出す。数値を汚さない。"""
        import contextlib
        import io

        with tempfile.TemporaryDirectory() as d:
            articles, queue, closed = self._setup(d)
            broken = os.path.join(d, "broken.json")
            with open(broken, "w", encoding="utf-8") as f:
                f.write("{not json")
            buf = io.StringIO()
            argv = ["rewrite_queue.py", "--articles-dir", articles, "--queue-dir", queue,
                    "--closed-prs", closed, "--backlog-count"]
            env = {"GITHUB_ACTIONS": "true", "JULES_RECENT_SESSIONS": broken}
            with mock.patch.object(sys, "argv", argv), mock.patch.dict(os.environ, env), \
                    contextlib.redirect_stdout(buf), \
                    contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(rq.main(), 0)
            self.assertRegex(buf.getvalue().strip(), r"^\d+$")

    def test_ceiling_excludes_source_waiting_but_not_cooling(self) -> None:
        """出典待ちの印が全マーカーの天井を埋めて、12 が積まなくなっていた (2026-12)。"""
        now = dt.datetime(2026, 12, 23, tzinfo=dt.timezone.utc)
        with tempfile.TemporaryDirectory() as d:
            articles, queue, _closed = self._setup(d)
            every = rq.eligible_rewrite_asins(articles, queue)
            waiting = sorted(every)[0]
            status = os.path.join(d, "source_status.json")
            with open(status, "w", encoding="utf-8") as f:
                json.dump({waiting: {"state": "article_short", "recheck_after": "2027-01-10"}}, f)
            self.assertEqual(rq.ceiling_asins(articles, queue, status, now=now), every - {waiting})
            # 見直しの期限が来たら、また数える
            later = dt.datetime(2027, 1, 11, tzinfo=dt.timezone.utc)
            self.assertEqual(rq.ceiling_asins(articles, queue, status, now=later), every)

    def test_cli_backlog_count_prints_only_the_number(self) -> None:
        import contextlib
        import io

        with tempfile.TemporaryDirectory() as d:
            articles, queue, closed = self._setup(d)
            buf = io.StringIO()
            argv = ["rewrite_queue.py", "--articles-dir", articles, "--queue-dir", queue,
                    "--closed-prs", closed, "--backlog-count"]
            with mock.patch.object(sys, "argv", argv), contextlib.redirect_stdout(buf):
                self.assertEqual(rq.main(), 0)
            self.assertRegex(buf.getvalue().strip(), r"^\d+$")
