"""#5490 — リライト待ちを「候補として足す」経路のテスト。

**何が壊れていたか**: `eligible_rewrite_asins` は pick-asin の *除外* を外すだけで、
候補列そのものは `data/raw/amazon.json` の `items[]` から作られる。リライト対象は
「既に記事がある古い ASIN」なので普段そこに居らず、idle-fill が prepend しても
日次の 01-fetch-products が amazon.json を作り直して消す。実測 2026-08-31 で
マーカー 172 件・消化 0 件・候補プールに居るもの 0 件だった。

ここで固定する不変条件:
  A. `pending_rewrite_candidates` は「待っている・素材がある・生成側が defer しない」
     ものだけを、依頼が古い順 (FIFO) で返す
  B. 03-invoke-jules の inline pick-asin と 12-rewrite-idle-fill の配線が消えていない
     (ワークフロー YAML は単体テストの外なので、ここで最低限の網を張る)
"""
from __future__ import annotations

import ast
import contextlib
import io
import json
import os
import pathlib
import re
import sys
import tempfile
import textwrap
import unittest

THIS_DIR = pathlib.Path(__file__).resolve().parent
REPO_ROOT = THIS_DIR.parent.parent  # amazon-clone/
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import rewrite_queue as rq  # type: ignore[import-not-found]

FIXTURES = THIS_DIR / "fixtures" / "rewrite_gate"


class PendingRewriteCandidatesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = pathlib.Path(self.tmp.name)
        self.articles = root / "articles"
        self.queue = root / "queue"
        self.per_asin = root / "per_asin"
        for d in (self.articles, self.queue, self.per_asin):
            d.mkdir()
        # is_generatable は score_per_asin_info を触るので既定で True に固定する。
        self._orig = rq.is_generatable
        rq.is_generatable = lambda asin: True  # type: ignore[assignment]
        self.addCleanup(self._restore)
        self.addCleanup(self.tmp.cleanup)

    def _restore(self):
        rq.is_generatable = self._orig  # type: ignore[assignment]

    def _marker(self, asin: str, old_slug: str, requested_at: str):
        (self.queue / f"{asin}.json").write_text(
            json.dumps({"asin": asin, "old_slug": old_slug, "requested_at": requested_at}),
            encoding="utf-8",
        )

    def _body(self, slug: str):
        (self.articles / f"{slug}.json").write_text("{}", encoding="utf-8")

    def _source(self, asin: str):
        d = self.per_asin / asin
        d.mkdir(parents=True, exist_ok=True)
        (d / "amazon.json").write_text("{}", encoding="utf-8")

    def _call(self, **kw):
        return rq.pending_rewrite_candidates(
            articles_dir=str(self.articles), queue_dir=str(self.queue),
            per_asin_root=str(self.per_asin), **kw)

    def test_returns_pending_in_requested_order(self):
        for asin, ts in (("B00000AAA1", "2026-08-20T00:00:00Z"),
                         ("B00000AAA2", "2026-08-10T00:00:00Z"),
                         ("B00000AAA3", "2026-08-15T00:00:00Z")):
            self._marker(asin, f"2026-05-01-{asin}", ts)
            self._body(f"2026-05-01-{asin}")
            self._source(asin)
        # FIFO。shuffle しないのは「毎回同じ 12 件を選び直して何も進まない」形に
        # 戻さないため。
        self.assertEqual(self._call(), ["B00000AAA2", "B00000AAA3", "B00000AAA1"])

    def test_gate_failing_articles_come_first(self):
        # #4828: 今の sources_v5 で不合格の記事を先に。その中・残りの中は FIFO のまま
        for asin, ts in (("B00000AAA1", "2026-08-01T00:00:00Z"),
                         ("B00000AAA2", "2026-08-02T00:00:00Z"),
                         ("B00000AAA3", "2026-12-16T00:00:00Z"),
                         ("B00000AAA4", "2026-12-15T00:00:00Z")):
            self._marker(asin, f"2026-05-01-{asin}", ts)
            self._body(f"2026-05-01-{asin}")
            self._source(asin)
        orig = rq.gate_fails
        rq.gate_fails = lambda slug, d="": slug.endswith(("AAA3", "AAA4"))  # type: ignore[assignment]
        self.addCleanup(setattr, rq, "gate_fails", orig)
        self.assertEqual(self._call(), ["B00000AAA4", "B00000AAA3", "B00000AAA1", "B00000AAA2"])

    def test_gate_fails_reads_the_old_article(self):
        # 読めない・空・判定できない記事は優先しない
        self.assertFalse(rq.gate_fails("", str(self.articles)))
        self.assertFalse(rq.gate_fails("2026-05-01-B00000AAA9", str(self.articles)))
        self._body("2026-05-01-B00000AAA1")
        self.assertFalse(rq.gate_fails("2026-05-01-B00000AAA1", str(self.articles)))
        (self.articles / "2026-05-02-B00000AAA2.json").write_text("{broken", encoding="utf-8")
        self.assertFalse(rq.gate_fails("2026-05-02-B00000AAA2", str(self.articles)))
        (self.articles / "2026-05-03-B00000AAA3.json").write_text("[]", encoding="utf-8")
        self.assertFalse(rq.gate_fails("2026-05-03-B00000AAA3", str(self.articles)))
        # 実際の記事の写し: 自己引用で不合格の記事 (2026-06-07-B0F1STNMN9) / 合格の記事 (2026-12-14-B0FCWVBQQY)
        self.assertTrue(rq.gate_fails(self._fixture("gate_fail_article", "2026-06-07-B00000FAIL"), str(self.articles)))
        self.assertFalse(rq.gate_fails(self._fixture("gate_pass_article", "2026-12-14-B00000PASS"), str(self.articles)))
        # v5 より前の日付の記事は sources_v5 の対象外なので、同じ中身でも優先しない
        data = json.loads((FIXTURES / "gate_fail_article.json").read_text(encoding="utf-8"))
        data["date"] = "2026-05-01"
        (self.articles / "2026-05-01-B00000LGCY.json").write_text(json.dumps(data), encoding="utf-8")
        self.assertFalse(rq.gate_fails("2026-05-01-B00000LGCY", str(self.articles)))

    def _fixture(self, name: str, slug: str) -> str:
        (self.articles / f"{slug}.json").write_bytes((FIXTURES / f"{name}.json").read_bytes())
        return slug

    def test_gate_failing_first_without_mock(self):
        # 判定を差し替えずに、待ち行列から先頭に出ることまで見る
        self._marker("B00000PASS", self._fixture("gate_pass_article", "2026-12-14-B00000PASS"), "2026-08-01T00:00:00Z")
        self._marker("B00000FAIL", self._fixture("gate_fail_article", "2026-06-07-B00000FAIL"), "2026-12-16T00:00:00Z")
        for asin in ("B00000PASS", "B00000FAIL"):
            self._source(asin)
        self.assertEqual(self._call(), ["B00000FAIL", "B00000PASS"])
        self.assertEqual(self._call(limit=1), ["B00000FAIL"])

    def test_drops_asin_whose_replacement_landed(self):
        self._marker("B00000AAA1", "2026-05-01-B00000AAA1", "2026-08-01T00:00:00Z")
        self._body("2026-05-01-B00000AAA1")
        self._body("2026-08-02-B00000AAA1")  # 新しい本体が着地した
        self._source("B00000AAA1")
        self.assertEqual(self._call(), [])

    def test_drops_asin_without_prompt_source(self):
        # build_jules_prompt.py は per_asin/<ASIN>/amazon.json が無いと
        # SystemExit する。生成に回しても必ず落ちるので候補にしない。
        self._marker("B00000AAA1", "2026-05-01-B00000AAA1", "2026-08-01T00:00:00Z")
        self._body("2026-05-01-B00000AAA1")
        self.assertEqual(self._call(), [])

    def test_drops_deferred_band(self):
        rq.is_generatable = lambda asin: asin != "B00000AAA2"  # type: ignore[assignment]
        for asin in ("B00000AAA1", "B00000AAA2"):
            self._marker(asin, f"2026-05-01-{asin}", "2026-08-01T00:00:00Z")
            self._body(f"2026-05-01-{asin}")
            self._source(asin)
        self.assertEqual(self._call(), ["B00000AAA1"])

    def test_limit_caps_the_result(self):
        for i, ts in enumerate(("2026-08-01T00:00:00Z", "2026-08-02T00:00:00Z",
                                "2026-08-03T00:00:00Z"), start=1):
            asin = f"B00000AAA{i}"
            self._marker(asin, f"2026-05-01-{asin}", ts)
            self._body(f"2026-05-01-{asin}")
            self._source(asin)
        self.assertEqual(self._call(limit=2), ["B00000AAA1", "B00000AAA2"])
        self.assertEqual(self._call(limit=0), [])

    def test_has_prompt_source(self):
        self._source("B00000AAA1")
        self.assertTrue(rq.has_prompt_source("B00000AAA1", str(self.per_asin)))
        self.assertFalse(rq.has_prompt_source("B00000AAA2", str(self.per_asin)))


class WorkflowWiringTests(unittest.TestCase):
    """配線が消えたら気づけるようにする (inline python はここ以外で走らない)。"""

    def _wf(self, name: str) -> str:
        return (REPO_ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")

    def test_pick_asin_inline_block_is_valid_python(self):
        src = self._wf("03-invoke-jules.yml")
        m = re.search(r"python3 - <<'PY'\n(.*?)\n\s*PY\n", src, re.S)
        self.assertIsNotNone(m, "inline pick-asin block not found")
        ast.parse(textwrap.dedent(m.group(1)))

    def _pick_src(self) -> str:
        # 規則の SSOT は article_pick.py (#9155)。03 はそれを呼ぶだけ。
        return (REPO_ROOT / "scripts" / "article_pick.py").read_text(encoding="utf-8")

    def test_pick_asin_delegates_to_article_pick(self):
        body = textwrap.dedent(
            re.search(r"python3 - <<'PY'\n(.*?)\n\s*PY\n",
                      self._wf("03-invoke-jules.yml"), re.S).group(1))
        self.assertIn("article_pick.pick_from_repo", body)
        # 規則を 03 側に書き戻すと 2 重管理に戻る (#9073 / #9155)
        self.assertNotIn("first_party_pool.json", body)
        self.assertNotIn("should_defer", body)

    def test_pick_asin_adds_rewrite_candidates_before_keyword_pool(self):
        body = self._pick_src()
        self.assertIn("pending_rewrite_candidates", body)
        self.assertIn("REWRITE_PICKS_PER_RUN", body)
        # 候補列の順序: first-party -> ranking -> rewrite -> keyword
        order = re.search(
            r"remaining\s*=\s*first_party_pool\s*\+\s*remaining_ranking\s*\+\s*rewrite_first\s*\+",
            body)
        self.assertIsNotNone(order, "rewrite_first must be spliced before remaining_kw")

    def test_first_party_is_exempt_from_info_zero_defer(self):
        # omcha-ops#264: first-party を先頭に置いても、#1600 の band=zero defer が
        # そのまま走ると落ちる (実測 2026-09-16: 手作業 8 件中 1 件が zero)。
        # 除外と、安全弁が first-party を数えないことの両方を守る。
        body = self._pick_src()
        self.assertIsNotNone(
            re.search(r"if a in first_party_set:\s*\n\s*kept\.append\(a\)\s*\n\s*continue", body),
            "first_party_set must bypass the band=zero defer")
        self.assertIn("kept_other", body)
        self.assertIsNotNone(
            re.search(r"if kept_other:\s*\n\s*remaining = kept", body),
            "pool-starvation valve must be judged on non-first-party candidates")

    def test_missing_first_party_pool_is_silent(self):
        # A (収集レーン) が入るまで data/raw/first_party_pool.json は存在しない。
        # ranking_pool と同じく黙って従来どおりにする (毎 run の ::warning:: を出さない)。
        import article_pick
        with tempfile.TemporaryDirectory() as tmp:
            with contextlib.redirect_stdout(io.StringIO()) as out, \
                    contextlib.redirect_stderr(io.StringIO()) as err:
                got = article_pick.load_first_party_pool(os.path.join(tmp, "missing.json"))
        self.assertEqual(got, [])
        self.assertEqual(out.getvalue() + err.getvalue(), "")

    def test_idle_fill_caps_the_backlog(self):
        src = self._wf("12-rewrite-idle-fill.yml")
        # 件数は rewrite_queue.backlog_asins (= eligible_rewrite_asins − #9239 の冷却中)。
        self.assertIn("rewrite_queue.py --backlog-count", src)
        self.assertIn("REWRITE_QUEUE_CAP", src)
        # 出典待ちの印は全マーカーの天井でも数えない (数えると積み込みが止まる)。
        self.assertIn("rewrite_queue.py --ceiling-count", src)
        # close 一覧が無いと冷却中を除けない。03 と同じ取り方で渡しているか。
        self.assertIn("CLOSED_ARTICLE_PRS=", src)

    def test_article_pick_uses_the_same_helper(self):
        src = (REPO_ROOT / "scripts" / "article_pick.py").read_text(encoding="utf-8")
        self.assertIn("pending_rewrite_candidates", src)
        self.assertIn("REWRITE_PICKS_PER_RUN", src)


if __name__ == "__main__":
    unittest.main()
