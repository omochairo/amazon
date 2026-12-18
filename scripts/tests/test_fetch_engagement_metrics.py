"""Unit tests for #10628 — 配信済み engagement 投稿の反応の取得と記録用 Markdown。

外部 API は叩かない。守りたいこと:
  1. 対象は JST の日付で区切る (schedule が数時間遅れても取りこぼし・二重計測しない)。
  2. Bluesky だけに流した row (post_id null) は X として測らない。
  3. 値は --out のファイルにだけ書き、標準出力に出さない (Actions のログは public)。
  4. token 未設定は黙って緑にしない。取得失敗は行を残したうえで run を赤にする。
"""
from __future__ import annotations

import io
import json
import pathlib
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta, timezone
from unittest import mock

THIS_DIR = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(THIS_DIR.parent))

import fetch_engagement_metrics as fem  # type: ignore[import-not-found]  # noqa: E402

JST = timezone(timedelta(hours=9))


def _row(rid, published_jst: str | None, post_id="p", **kw):
    at = None
    if published_jst:
        at = datetime.fromisoformat(published_jst).replace(tzinfo=JST).astimezone(timezone.utc).isoformat()
    return {"id": rid, "post_id": post_id, "published_at": at, "category": "daily",
            "subcategory": "vent", "text": kw.get("text", "本文"), }


class SelectTest(unittest.TestCase):
    def test_jst_date_boundary(self):
        rows = [
            _row("before", "2026-10-24T23:59:00"),
            _row("first", "2026-10-25T00:00:00"),
            _row("late", "2026-10-25T23:50:00"),   # UTC では 10-25 14:50
            _row("early", "2026-10-25T08:00:00"),  # UTC では 10-24 23:00
            _row("after", "2026-10-26T00:00:00"),
            _row("bluesky-only", "2026-10-25T12:00:00", post_id=None),
            _row("unpublished", None),
        ]
        got = [r["id"] for r in fem.select_rows(rows, date(2026, 10, 25))]
        self.assertEqual(got, ["first", "early", "late"])


class ParseTest(unittest.TestCase):
    def test_buffer_values_mapped(self):
        payload = {"data": {"post": {"metricsUpdatedAt": "2026-10-27T00:00:00Z", "metrics": [
            {"type": "impressions", "value": 120.0}, {"type": "reactions", "value": 3.0},
            {"type": "engagementRate", "value": 2.5}, {"type": "unknownType", "value": 9.0}]}}}
        with mock.patch.object(fem, "_http", return_value=(200, payload)):
            values, updated = fem.fetch_buffer_metrics("p1", "t")
        self.assertEqual(values, {"表示": 120.0, "いいね": 3.0, "反応率%": 2.5})
        self.assertEqual(updated, "2026-10-27T00:00:00Z")

    def test_buffer_scope_error(self):
        payload = {"errors": [{"message": "x", "extensions": {"code": "INSUFFICIENT_SCOPE"}}]}
        with mock.patch.object(fem, "_http", return_value=(200, payload)):
            self.assertEqual(fem.fetch_buffer_metrics("p1", "t"), (None, "errors=INSUFFICIENT_SCOPE"))

    def test_threads_values_and_total_value(self):
        payload = {"data": [
            {"name": "views", "values": [{"value": 300}]},
            {"name": "likes", "total_value": {"value": 7}},
            {"name": "replies", "values": [{"value": 1}]}]}
        with mock.patch.object(fem, "_http", return_value=(200, payload)):
            values, _ = fem.fetch_threads_insights("m1", "t")
        self.assertEqual(values, {"表示": 300, "いいね": 7, "返信": 1})

    def test_threads_denied(self):
        with mock.patch.object(fem, "_http", return_value=(400, {"error": {"code": 10}})):
            self.assertEqual(fem.fetch_threads_insights("m1", "t"), (None, "http=400 code=10"))


class MarkdownTest(unittest.TestCase):
    def test_table_and_json_block(self):
        recs = [
            {"channel": "X", "id": "e1", "post_id": "p1", "published_jst": "16:26", "category": "news",
             "subcategory": "台風", "text": "a|b " + "長" * 60, "metrics": {"表示": 120.0, "反応率%": 2.5},
             "note": ""},
            {"channel": "Threads", "id": "e2", "post_id": "m1", "published_jst": "14:10", "category": "daily",
             "subcategory": None, "text": "t", "metrics": None, "note": "http=400"},
        ]
        md = fem.build_markdown(date(2026, 10, 25), recs, datetime(2026, 10, 28, 3, 0, tzinfo=timezone.utc))
        self.assertIn("## 2026-10-25（JST）に配信した分", md)
        self.assertIn("| X | 16:26 | news/台風 | a｜b ", md)   # 表を壊す | を置換
        self.assertIn("| 120 | - | - | - | - | - | - | 2.5 |", md)
        self.assertIn("| Threads | 14:10 | daily/- | t | 取得失敗 |", md)
        blob = md.split("<!-- engagement-metrics-json\n", 1)[1].split("\n-->", 1)[0]
        self.assertEqual(json.loads(blob)["records"][0]["metrics"]["表示"], 120.0)

    def test_empty(self):
        md = fem.build_markdown(date(2026, 10, 25), [], datetime(2026, 10, 28, tzinfo=timezone.utc))
        self.assertIn("対象の投稿なし", md)


class MainTest(unittest.TestCase):
    def _run(self, env, records):
        with tempfile.TemporaryDirectory() as d:
            out = pathlib.Path(d) / "m.md"
            buf = io.StringIO()
            with mock.patch.dict("os.environ", env, clear=True), \
                 mock.patch.object(fem, "collect", return_value=records), redirect_stdout(buf):
                code = fem.main(["--out", str(out)])
            return code, buf.getvalue(), out.read_text(encoding="utf-8") if out.exists() else ""

    def test_missing_token_is_red(self):
        code, stdout, _ = self._run({"BUFFER_ACCESS_TOKEN": "t"}, [])
        self.assertEqual(code, 2)
        self.assertIn("THREADS_ACCESS_TOKEN", stdout)

    def test_values_only_in_file(self):
        rec = {"channel": "X", "id": "e1", "post_id": "p1", "published_jst": "16:26", "category": "news",
               "subcategory": "x", "text": "本文", "metrics": {"表示": 98765.0}, "note": ""}
        code, stdout, md = self._run({"BUFFER_ACCESS_TOKEN": "t", "THREADS_ACCESS_TOKEN": "t"}, [rec])
        self.assertEqual(code, 0)
        self.assertIn("98765", md)
        self.assertNotIn("98765", stdout)
        self.assertNotIn("本文", stdout)

    def test_failure_is_red_but_written(self):
        rec = {"channel": "Threads", "id": "e2", "post_id": "m1", "published_jst": "14:10", "category": "daily",
               "subcategory": "x", "text": "t", "metrics": None, "note": "http=400"}
        code, stdout, md = self._run({"BUFFER_ACCESS_TOKEN": "t", "THREADS_ACCESS_TOKEN": "t"}, [rec])
        self.assertEqual(code, 1)
        self.assertIn("取得失敗", md)
        self.assertIn("::warning::[Threads] 取得失敗 (http=400)", stdout)


class ArticleSourceTest(unittest.TestCase):
    """navi-brain#139 — 記事投稿 (sns_published.json の x_posts) も X として測る。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        d = pathlib.Path(self._tmp.name)
        self.qx, self.qth, self.sp = d / "qx.jsonl", d / "qth.jsonl", d / "sp.json"
        self.qx.write_text(json.dumps(_row("eng", "2026-10-25T14:00:00", post_id="e1")) + "\n",
                           encoding="utf-8")
        self.qth.write_text(json.dumps(_row("th", "2026-10-25T14:00:00", post_id="t1")) + "\n",
                            encoding="utf-8")
        at = datetime(2026, 10, 25, 23, 30, tzinfo=JST).astimezone(timezone.utc).isoformat()
        self.sp.write_text(json.dumps({"published": ["B0ART00001"], "x_posts": {
            "B0ART00001": {"post_id": "a1", "published_at": at, "text": "記事\n\n→ https://x"},
        }}), encoding="utf-8")
        self._patches = [mock.patch.object(fem, "QUEUE_X", self.qx),
                         mock.patch.object(fem, "QUEUE_THREADS", self.qth),
                         mock.patch.object(fem, "SNS_PUBLISHED", self.sp),
                         mock.patch.object(fem, "fetch_buffer_metrics", return_value=({"表示": 1}, "")),
                         mock.patch.object(fem, "fetch_threads_insights", return_value=({"表示": 2}, "")),
                         mock.patch.object(fem, "resolve_threads_username", return_value=("me", "")),
                         mock.patch.object(fem, "fetch_threads_conversation",
                                           return_value=({"other_replies": 1, "own_replies": 1,
                                                          "own_self_replies": 0,
                                                          "has_conversation": True}, ""))]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in self._patches:
            p.stop()
        self._tmp.cleanup()

    def _ids(self, source):
        return [(r["channel"], r["id"]) for r in fem.collect(date(2026, 10, 25), "x", "t", source)]

    def test_all_includes_article_in_time_order(self):
        self.assertEqual(self._ids("all"),
                         [("X", "eng"), ("X", "article-x-B0ART00001"), ("Threads", "th")])

    def test_article_only_skips_engagement_rows(self):
        self.assertEqual(self._ids("article"), [("X", "article-x-B0ART00001")])

    def test_engagement_only_matches_old_behaviour(self):
        self.assertEqual(self._ids("engagement"), [("X", "eng"), ("Threads", "th")])

    def test_article_row_shape(self):
        rec = [r for r in fem.collect(date(2026, 10, 25), "x", "t", "article")][0]
        self.assertEqual((rec["category"], rec["subcategory"], rec["post_id"], rec["published_jst"]),
                         ("article", "B0ART00001", "a1", "23:30"))

    def test_missing_or_broken_state_is_empty(self):
        self.sp.write_text("{broken", encoding="utf-8")
        self.assertEqual(self._ids("article"), [])
        self.sp.unlink()
        self.assertEqual(self._ids("article"), [])

    def test_article_x_only_does_not_need_threads_token(self):
        # #279 で記事投稿の Threads も測るので、Threads の token が要らないのは X だけに絞ったとき
        out = pathlib.Path(self._tmp.name) / "out.md"
        with mock.patch.dict("os.environ", {"BUFFER_ACCESS_TOKEN": "x", "THREADS_ACCESS_TOKEN": ""}), \
                redirect_stdout(io.StringIO()):
            self.assertEqual(fem.main(["--out", str(out), "--source", "article", "--channel", "X"]), 0)
            self.assertEqual(fem.main(["--out", str(out), "--source", "article"]), 2)
            self.assertEqual(fem.main(["--out", str(out), "--source", "all"]), 2)

    def test_threads_and_bluesky_article_posts_are_measured(self):
        # navi-brain#279 R2: 記事投稿の Threads・Bluesky も測る
        at = datetime(2026, 10, 25, 20, 0, tzinfo=JST).astimezone(timezone.utc).isoformat()
        state = json.loads(self.sp.read_text(encoding="utf-8"))
        state["threads_posts"] = {"B0ART00001": {"post_id": "t9", "published_at": at, "text": "フック"}}
        state["bluesky_posts"] = {"B0ART00001": {"post_id": "at://did:plc:abc/app.bsky.feed.post/1",
                                                 "published_at": at, "text": "カード"}}
        self.sp.write_text(json.dumps(state), encoding="utf-8")
        with mock.patch.object(fem, "fetch_bluesky_metrics", return_value=({"いいね": 3}, "")):
            recs = fem.collect(date(2026, 10, 25), "x", "t", "article")
        self.assertEqual([(r["channel"], r["id"], r["post_id"]) for r in recs], [
            ("X", "article-x-B0ART00001", "a1"),
            ("Threads", "article-threads-B0ART00001", "t9"),
            ("Bluesky", "article-bluesky-B0ART00001", "at://did:plc:abc/app.bsky.feed.post/1"),
        ])

    def test_bluesky_engagement_posts_come_from_x_queue(self):
        # navi-brain#279 R2: X のキューを Bluesky に流した row (post_id null) は Bluesky として測る
        row = _row("bsky-only", "2026-10-25T15:00:00", post_id=None)
        row["bluesky_post_id"] = "at://did:plc:abc/app.bsky.feed.post/2"
        with self.qx.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")
        with mock.patch.object(fem, "fetch_bluesky_metrics", return_value=({"いいね": 0}, "")):
            ids = [(r["channel"], r["id"]) for r in fem.collect(date(2026, 10, 25), "x", "t", "engagement")]
        self.assertEqual(ids, [("X", "eng"), ("Threads", "th"), ("Bluesky", "bsky-only")])

    def test_heading_marks_article_only_runs(self):
        md = fem.build_markdown(date(2026, 10, 25), [], datetime(2026, 10, 28, tzinfo=timezone.utc), "article")
        self.assertTrue(md.startswith("## 2026-10-25（JST）に配信した分（記事投稿のみ）"))
        md = fem.build_markdown(date(2026, 10, 25), [], datetime(2026, 10, 28, tzinfo=timezone.utc))
        self.assertTrue(md.startswith("## 2026-10-25（JST）に配信した分\n"))


class ConversationTest(unittest.TestCase):
    """会話の有無で比べられるように、Threads の投稿ごとに往復を数える。"""

    ITEMS = [
        {"id": "a", "username": "papa", "replied_to": {"id": "m1"}},
        {"id": "b", "username": "me", "replied_to": {"id": "a"}},       # 相手への返信
        {"id": "c", "username": "papa", "replied_to": {"id": "b"}},
        {"id": "d", "username": "me", "replied_to": {"id": "m1"}},      # 自分の補足
        {"id": "e", "username": "me", "replied_to": {"id": "d"}},       # 自分の連投
        {"id": "f", "username": "other", "replied_to": {"id": "a"}},    # 第三者同士
    ]

    def test_counts(self):
        got = fem.count_conversation("m1", self.ITEMS, "me")
        self.assertEqual(got, {"other_replies": 3, "own_replies": 1, "own_self_replies": 2,
                               "has_conversation": True})

    def test_self_replies_only_is_not_conversation(self):
        got = fem.count_conversation("m1", self.ITEMS[3:5], "me")
        self.assertEqual((got["own_replies"], got["has_conversation"]), (0, False))

    def test_others_only_is_not_conversation(self):
        got = fem.count_conversation("m1", [self.ITEMS[0]], "me")
        self.assertEqual((got["other_replies"], got["has_conversation"]), (1, False))

    def test_fetch_follows_paging_and_reports_failure(self):
        pages = [(200, {"data": self.ITEMS[:2], "paging": {"next": "https://x/next"}}),
                 (200, {"data": self.ITEMS[2:3]})]
        with mock.patch.object(fem, "_http", side_effect=pages):
            got, note = fem.fetch_threads_conversation("m1", "t", "me")
        self.assertEqual((got["other_replies"], got["own_replies"], note), (2, 1, ""))
        with mock.patch.object(fem, "_http", return_value=(500, None)):
            self.assertEqual(fem.fetch_threads_conversation("m1", "t", "me"), (None, "conversation http=500"))

    def test_columns_json_and_heading(self):
        recs = [
            {"channel": "Threads", "id": "e2", "post_id": "m1", "published_jst": "14:10", "category": "daily",
             "subcategory": "vent", "text": "t", "metrics": {"表示": 50}, "note": "",
             "conversation": {"other_replies": 2, "own_replies": 1, "own_self_replies": 0,
                              "has_conversation": True}, "conversation_note": ""},
            {"channel": "X", "id": "e1", "post_id": "p1", "published_jst": "16:26", "category": "news",
             "subcategory": "x", "text": "x", "metrics": {"表示": 9}, "note": ""},
        ]
        md = fem.build_markdown(date(2026, 10, 25), recs, datetime(2026, 11, 1, tzinfo=timezone.utc), days_ago=7)
        self.assertTrue(md.startswith("## 2026-10-25（JST）に配信した分（7 日後の再測定）"))
        self.assertIn("| 相手の返信 | 自分の返信 |", md)
        self.assertIn("| 50 | - | - | - | - | - | - | - | - | 2 | 1 |", md)
        self.assertIn("| 9 | - | - | - | - | - | - | - | - | - |", md)
        blob = json.loads(md.split("<!-- engagement-metrics-json\n", 1)[1].split("\n-->", 1)[0])
        self.assertEqual(blob["days_ago"], 7)
        self.assertTrue(blob["records"][0]["conversation"]["has_conversation"])

    def test_conversation_failure_is_warning_only_and_values_stay_out_of_stdout(self):
        rec = {"channel": "Threads", "id": "e2", "post_id": "m1", "published_jst": "14:10", "category": "daily",
               "subcategory": "x", "text": "本文", "metrics": {"表示": 4321}, "note": "",
               "conversation": None, "conversation_note": "conversation http=500"}
        with tempfile.TemporaryDirectory() as d:
            out = pathlib.Path(d) / "m.md"
            buf = io.StringIO()
            with mock.patch.dict("os.environ", {"BUFFER_ACCESS_TOKEN": "t", "THREADS_ACCESS_TOKEN": "t"},
                                 clear=True), \
                    mock.patch.object(fem, "collect", return_value=[rec]), redirect_stdout(buf):
                code = fem.main(["--out", str(out)])
            md = out.read_text(encoding="utf-8")
        self.assertEqual(code, 0)
        self.assertIn("::warning::[Threads] 会話の取得失敗 (conversation http=500)", buf.getvalue())
        self.assertNotIn("4321", buf.getvalue())
        self.assertIn("4321", md)

    def test_collect_attaches_conversation_to_threads_only(self):
        with tempfile.TemporaryDirectory() as d:
            qx, qth = pathlib.Path(d) / "qx.jsonl", pathlib.Path(d) / "qth.jsonl"
            qx.write_text(json.dumps(_row("x1", "2026-10-25T10:00:00", post_id="p1")) + "\n", encoding="utf-8")
            qth.write_text(json.dumps(_row("t1", "2026-10-25T11:00:00", post_id="m1")) + "\n"
                           + json.dumps(_row("t2", "2026-10-25T12:00:00", post_id="m2")) + "\n",
                           encoding="utf-8")
            conv = {"other_replies": 0, "own_replies": 0, "own_self_replies": 0, "has_conversation": False}
            with mock.patch.object(fem, "QUEUE_X", qx), mock.patch.object(fem, "QUEUE_THREADS", qth), \
                    mock.patch.object(fem, "SNS_PUBLISHED", pathlib.Path(d) / "none.json"), \
                    mock.patch.object(fem, "fetch_buffer_metrics", return_value=({"表示": 1}, "")), \
                    mock.patch.object(fem, "fetch_threads_insights", return_value=({"表示": 2}, "")), \
                    mock.patch.object(fem, "resolve_threads_username", return_value=("me", "")) as me, \
                    mock.patch.object(fem, "fetch_threads_conversation", return_value=(conv, "")):
                recs = fem.collect(date(2026, 10, 25), "x", "t", "all")
        self.assertEqual(me.call_count, 1)  # /me は 1 run 1 回
        self.assertEqual([r["conversation"] is None for r in recs], [True, False, False])




class PinterestMetricsTest(unittest.TestCase):
    def test_pinterest_columns_and_unknown_kept(self):
        payload = {"data": {"post": {"metricsUpdatedAt": "2026-12-11T00:00:00Z", "metrics": [
            {"type": "impressions", "value": 50.0}, {"type": "saves", "value": 2.0},
            {"type": "clicks", "value": 1.0}, {"type": "outboundClicks", "value": 1.0}]}}}
        with mock.patch.object(fem, "_http", return_value=(200, payload)):
            values, _ = fem.fetch_buffer_metrics("p1", "t", fem.PINTEREST_COLUMNS, keep_unknown=True)
        self.assertEqual(values, {"表示": 50.0, "保存": 2.0, "クリック": 1.0, "outboundClicks": 1.0})

    def test_pinterest_rows_use_title_as_text(self):
        import json as _json
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            p = pathlib.Path(td) / "d.json"
            p.write_text(_json.dumps({"posted": {"40": {
                "slug": "d", "published_at": "2026-12-10T03:00:00+00:00", "x": None,
                "pinterest": {"post_id": "bp1", "board": "B", "title": "題"}}}}), encoding="utf-8")
            rows = fem.load_diagram_rows(p, "pinterest")
        self.assertEqual(rows[0]["post_id"], "bp1")
        self.assertEqual(rows[0]["text"], "題")
        self.assertEqual(rows[0]["id"], "diagram-pinterest-40")


class DiagramLoopTest(unittest.TestCase):
    """書き方・試し投稿・返信の有無・Bluesky を #140 の行に残す (navi-brain#273)。"""

    def _rows(self, posted, channel):
        import json as _json
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            p = pathlib.Path(td) / "d.json"
            p.write_text(_json.dumps({"posted": posted}), encoding="utf-8")
            return fem.load_diagram_rows(p, channel)

    def test_variant_and_reply_ok(self):
        posted = {
            "1": {"slug": "a", "published_at": "2026-12-10T03:00:00+00:00",
                  "threads": {"post_id": "t1", "text": "x", "variant": "title_reply", "reply_id": None}},
            "2": {"slug": "b", "published_at": "2026-12-11T03:00:00+00:00",
                  "threads": {"post_id": "t2", "text": "y", "variant": "title_reply", "reply_id": "r2"}},
            "3": {"slug": "c", "published_at": "2026-12-12T03:00:00+00:00",
                  "threads": {"post_id": "t3", "text": "z", "variant": "head"}},
        }
        rows = {r["subcategory"]: r for r in self._rows(posted, "threads")}
        self.assertFalse(rows["a"]["reply_ok"])
        self.assertTrue(rows["b"]["reply_ok"])
        self.assertNotIn("reply_ok", rows["c"])
        self.assertEqual(rows["c"]["variant"], "head")
        self.assertFalse(rows["c"]["trial"])

    def test_trial_pin_keeps_its_own_time(self):
        posted = {"6307": {"slug": "s", "published_at": "2026-12-10T03:00:00+00:00",
                           "pinterest": {"post_id": "p", "board": "B", "trial": True,
                                         "published_at": "2026-12-09T08:03:00+00:00"}}}
        row = self._rows(posted, "pinterest")[0]
        self.assertEqual(row["published_at"], "2026-12-09T08:03:00+00:00")
        self.assertTrue(row["trial"])

    def test_note_marks_trial(self):
        posted = {"9": {"slug": "s", "published_at": "2026-12-09T03:00:00+00:00", "note": "試し投稿",
                        "x": {"post_id": "x9", "text": "t"}}}
        self.assertTrue(self._rows(posted, "x")[0]["trial"])

    def test_bluesky_row_uses_uri(self):
        posted = {"5": {"slug": "s", "published_at": "2026-12-09T03:00:00+00:00",
                        "bluesky": {"uri": "at://did:plc:x/app.bsky.feed.post/1", "variant": "title"}}}
        row = self._rows(posted, "bluesky")[0]
        self.assertEqual(row["post_id"], "at://did:plc:x/app.bsky.feed.post/1")
        self.assertEqual(row["variant"], "title")

    def test_fetch_bluesky_metrics(self):
        payload = {"posts": [{"likeCount": 3, "repostCount": 1, "replyCount": 0, "quoteCount": 0}]}
        with mock.patch.object(fem, "_http", return_value=(200, payload)) as h:
            values, note = fem.fetch_bluesky_metrics("at://x")
        self.assertEqual(values, {"いいね": 3, "リポスト": 1, "返信": 0, "引用": 0})
        self.assertEqual(note, "")
        self.assertIn("uris=at%3A%2F%2Fx", h.call_args[0][0].full_url)
        with mock.patch.object(fem, "_http", return_value=(200, {"posts": []})):
            self.assertEqual(fem.fetch_bluesky_metrics("at://x"), (None, "not_found"))

    def test_collect_channel_filter_and_record_fields(self):
        from datetime import date
        rows = [{"id": "diagram-bluesky-5", "post_id": "at://p", "published_at": "2026-12-09T03:00:00+00:00",
                 "category": "diagram", "subcategory": "s", "text": "", "variant": "title", "trial": False}]

        def fake_rows(path, channel):
            return rows if channel == "bluesky" else []

        with mock.patch.object(fem, "load_diagram_rows", side_effect=fake_rows), \
             mock.patch.object(fem, "fetch_bluesky_metrics", return_value=({"いいね": 1}, "")):
            recs = fem.collect(date(2026, 12, 9), "x", "t", "diagram", "Bluesky")
            none = fem.collect(date(2026, 12, 9), "x", "t", "diagram", "Pinterest")
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["channel"], "Bluesky")
        self.assertEqual(recs[0]["variant"], "title")
        self.assertFalse(recs[0]["trial"])
        self.assertEqual(none, [])


class FollowersTest(unittest.TestCase):
    """navi-brain#279 R1 — フォロワー数を 1 日 1 回、値はファイルにだけ書く。"""

    def test_threads_followers_total_value(self):
        payload = {"data": [{"name": "followers_count", "total_value": {"value": 151}}]}
        with mock.patch.object(fem, "_http", return_value=(200, payload)):
            self.assertEqual(fem.fetch_threads_followers("t"), (151, ""))
        with mock.patch.object(fem, "_http", return_value=(400, {"error": {"code": 10}})):
            self.assertEqual(fem.fetch_threads_followers("t"), (None, "http=400 code=10"))

    def test_bluesky_followers(self):
        with mock.patch.object(fem, "_http", return_value=(200, {"followersCount": 12})):
            self.assertEqual(fem.fetch_bluesky_followers("did:plc:abc"), (12, ""))
        self.assertEqual(fem.fetch_bluesky_followers(""), (None, "no_actor"))

    def test_actor_from_recorded_uri(self):
        with tempfile.TemporaryDirectory() as d:
            d = pathlib.Path(d)
            dp = d / "diagram.json"
            dp.write_text(json.dumps({"posted": {"1": {"slug": "s", "bluesky": {
                "uri": "at://did:plc:xyz123/app.bsky.feed.post/3", "published_at": "2026-12-01T00:00:00+00:00"}}}}),
                encoding="utf-8")
            with mock.patch.object(fem, "QUEUE_X", d / "none.jsonl"), \
                    mock.patch.object(fem, "DIAGRAM_POSTS", dp), \
                    mock.patch.object(fem, "SNS_PUBLISHED", d / "none.json"), \
                    mock.patch.dict("os.environ", {"BLUESKY_ACTOR": ""}):
                self.assertEqual(fem.find_bluesky_actor(), "did:plc:xyz123")

    def test_main_writes_json_block_and_keeps_values_out_of_stdout(self):
        with tempfile.TemporaryDirectory() as d:
            out = pathlib.Path(d) / "f.md"
            buf = io.StringIO()
            with mock.patch.object(fem, "fetch_threads_followers", return_value=(98765, "")), \
                    mock.patch.object(fem, "fetch_bluesky_followers", return_value=(None, "http=500")), \
                    mock.patch.object(fem, "find_bluesky_actor", return_value="did:plc:x"), \
                    mock.patch.dict("os.environ", {"THREADS_ACCESS_TOKEN": "t", "BUFFER_ACCESS_TOKEN": ""}), \
                    redirect_stdout(buf):
                rc = fem.main(["--followers", "--out", str(out)])
            self.assertEqual(rc, 1)  # 取れない SNS があれば赤
            self.assertNotIn("98765", buf.getvalue())
            md = out.read_text(encoding="utf-8")
            block = md.split("<!-- follower-counts-json", 1)[1].split("-->", 1)[0]
            counts = {c["channel"]: c["followers"] for c in json.loads(block)["counts"]}
            self.assertEqual(counts, {"Threads": 98765, "Bluesky": None})

    def test_main_followers_needs_threads_token(self):
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.dict("os.environ", {"THREADS_ACCESS_TOKEN": ""}), redirect_stdout(io.StringIO()):
            self.assertEqual(fem.main(["--followers", "--out", str(pathlib.Path(d) / "f.md")]), 2)


if __name__ == "__main__":
    unittest.main()
