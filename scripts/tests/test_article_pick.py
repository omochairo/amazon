"""#9073 — 記事の候補選定 (article_pick) が 03-invoke-jules.yml の pick-asin と
同じ結果を返すことを固定する。

03 の inline Python (heredoc) をそのまま取り出し、同じ入力ファイル・同じ seed・
同じ偽モジュール (rewrite_queue / score_per_asin_info) で両方を実行して、
出力 (並び順と出自) を比べる。元は GitLab 側の Jules 記事生成とも比べていたが、
そちらは削除した (amazon-navi-brain#170)。
"""
from __future__ import annotations

import contextlib
import json
import os
import pathlib
import re
import sys
import tempfile
import textwrap
import types
import unittest
from unittest import mock

THIS_DIR = pathlib.Path(__file__).resolve().parent
REPO_ROOT = THIS_DIR.parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import article_pick  # noqa: E402
import score_per_asin_info as real_scorer  # noqa: E402


def _asin(n: int) -> str:
    return f"B0TEST{n:04d}"


def _wf03_pick_source() -> str:
    text = (REPO_ROOT / ".github" / "workflows" / "03-invoke-jules.yml").read_text(encoding="utf-8")
    m = re.search(r"python3 - <<'PY'\n(.*?)\n\s*PY\n", text, re.S)
    assert m, "03-invoke-jules.yml の pick-asin heredoc が見つからない"
    return textwrap.dedent(m.group(1))


def _pick_like_writer(gl):
    """記事の候補選定を、既存記事・open の PR・ロックを除いて article_pick に渡す。

    元は GitLab 側の Jules 記事生成 (invoke_jules_repoless.pick_candidates) をここで
    呼んでいた。そちらは削除した (amazon-navi-brain#170) ので、同じ手順をここに持ち、
    03 の pick-asin と article_pick が同じ結果を返すことを引き続き確かめる。
    """
    import glob
    existing = set()
    for path in glob.glob("data/articles/*.json"):
        base = os.path.basename(path)
        if base.endswith((".enrichment.json", ".quality.json", ".seo.json")):
            continue
        m = re.search(r"(B0[A-Z0-9]{8})", base)
        if m:
            existing.add(m.group(1))
    try:
        import rewrite_queue as rq
        existing -= rq.eligible_rewrite_asins("data/articles")
    except Exception:
        pass
    for text in gl.open_mr_titles():
        for m in re.finditer(r"(B0[A-Z0-9]{8})", text.upper()):
            existing.add(m.group(1))
    for asin in gl.lock_branches():
        if re.fullmatch(r"B0[A-Z0-9]{8}", asin):
            existing.add(asin)
    return article_pick.pick_from_repo(existing, os.environ.get("CI_PIPELINE_ID", ""))


class FakeGitLab:
    def __init__(self, open_titles, locked):
        self._open, self._locked = open_titles, locked

    def open_mr_titles(self):
        return list(self._open)

    def lock_branches(self):
        return list(self._locked)


class ParityTest(unittest.TestCase):
    def _fixture(self, tmp, *, first_party=None, bands=None, hosts=None, no_amazon=(),
                 off_genre=(), blocked=()):
        root = pathlib.Path(tmp)
        (root / "data" / "raw").mkdir(parents=True)
        (root / "data" / "articles").mkdir(parents=True)
        (root / "tmp").mkdir()
        items = []
        for n in range(1, 21):
            item = {"asin": _asin(n)}
            if n % 3 == 0:
                item.update(lane="demand", source_keyword=f"kw{n}")
            elif n % 3 == 1:
                item["lane"] = "supply-random"
            items.append(item)
        items.append({"asin": "4910762175"})  # B0 形式でないものは候補にしない
        (root / "data" / "raw" / "amazon.json").write_text(
            json.dumps({"items": items}), encoding="utf-8")
        ranking = [_asin(n) for n in (2, 5, 31, 32, 33, 34)]
        (root / "data" / "raw" / "ranking_pool.json").write_text(
            json.dumps({"asins": ranking + ["9784000000000"]}), encoding="utf-8")
        if first_party is not None:
            (root / "data" / "raw" / "first_party_pool.json").write_text(
                json.dumps({"asins": first_party}), encoding="utf-8")
            # #9155: 商品データ (per_asin amazon.json の item) がある ASIN だけ pick される
            for a in first_party:
                if a in no_amazon:
                    continue
                d = root / "data" / "raw" / "per_asin" / a
                d.mkdir(parents=True, exist_ok=True)
                item = {"asin": a, "title": f"商品 {a}"}
                if a in off_genre:  # #9155: 取得時ゲートを通らない first-party のジャンル不一致
                    item["browse_nodes"] = [{"id": "1", "name": "漂白剤", "root": "ドラッグストア"}]
                (d / "amazon.json").write_text(
                    json.dumps({"asin": a, "item": item}), encoding="utf-8")
        # #9155: first-party 以外のプールにも、取得時ゲートを素通りしたジャンル不一致が居うる
        for a in off_genre:
            if first_party and a in first_party:
                continue
            d = root / "data" / "raw" / "per_asin" / a
            d.mkdir(parents=True, exist_ok=True)
            (d / "amazon.json").write_text(json.dumps({"asin": a, "item": {
                "asin": a, "title": f"工作材料 {a}",
                "browse_nodes": [{"id": "2033480051", "name": "木材", "root": "DIY・工具・ガーデン"}],
            }}), encoding="utf-8")
        if blocked:
            (root / "data" / "asin_blocklist.json").write_text(json.dumps(
                {"blocked": [{"asin": a, "reason": "test"} for a in blocked]}), encoding="utf-8")
        for n in (1, 4, 50):  # 既存記事 (50 はリライト待ち)
            (root / "data" / "articles" / f"2026-01-01-{_asin(n)}.json").write_text("{}")
        (root / "data" / "articles" / f"2026-01-01-{_asin(7)}.quality.json").write_text("{}")
        open_titles = [f"feat: generate article JSON for {_asin(8)}"]
        locked = [_asin(9), _asin(32)]
        (root / "tmp" / "open_titles.txt").write_text("\n".join(open_titles) + "\n", encoding="utf-8")
        (root / "tmp" / "locked.txt").write_text("\n".join(locked) + "\n", encoding="utf-8")

        bands = bands or {}
        hosts = hosts or {}
        scorer = types.ModuleType("score_per_asin_info")
        scorer.score_asin = lambda a: {"band": bands.get(a, "rich"),
                                       "third_party_hosts": hosts.get(a, 0)}
        scorer.should_defer = real_scorer.should_defer
        rq = types.ModuleType("rewrite_queue")
        rq.eligible_rewrite_asins = lambda d: {_asin(50)}
        rq.pending_rewrite_candidates = lambda d: [_asin(50), _asin(51), _asin(52), _asin(5)]
        return root, FakeGitLab(open_titles, locked), {"score_per_asin_info": scorer,
                                                       "rewrite_queue": rq}

    @contextlib.contextmanager
    def _env(self, root, modules, seed):
        saved_mods = {k: sys.modules.get(k) for k in modules}
        saved_env = {k: os.environ.get(k) for k in
                     ("GITHUB_RUN_ID", "CI_PIPELINE_ID", "INPUT_ASIN",
                      "FIRST_PARTY_PICKS_PER_RUN", "REWRITE_PICKS_PER_RUN")}
        cwd = os.getcwd()
        sys.modules.update(modules)
        for k in saved_env:
            os.environ.pop(k, None)
        os.environ["GITHUB_RUN_ID"] = os.environ["CI_PIPELINE_ID"] = seed
        os.chdir(root)
        try:
            with contextlib.redirect_stdout(open(os.devnull, "w", encoding="utf-8")):
                yield
        finally:
            os.chdir(cwd)
            for k, v in saved_mods.items():
                if v is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = v
            for k, v in saved_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def _both(self, seed="12345", **fixture):
        with tempfile.TemporaryDirectory() as tmp:
            root, gl, modules = self._fixture(tmp, **fixture)
            src = _wf03_pick_source().replace("/tmp/", (root / "tmp").as_posix() + "/")
            with self._env(root, modules, seed):
                exec(compile(src, "03-invoke-jules.yml:pick-asin", "exec"), {"__name__": "__wf03__"})
                with open(root / "tmp" / "shuffled.jsonl", encoding="utf-8") as f:
                    wf03 = [json.loads(line) for line in f if line.strip()]
                ours = _pick_like_writer(gl)
        return wf03, ours

    def test_mixed_pools_match(self):
        fp = [_asin(60), _asin(1), _asin(61), _asin(62)]  # 1 は既存記事 → 除外、上限 2 件
        bands = {_asin(n): "zero" for n in (3, 60)}
        bands.update({_asin(31): "unfetched", _asin(33): "unfetched"})
        for seed in ("1", "12345", "37399969493"):
            with self.subTest(seed=seed):
                wf03, ours = self._both(seed, first_party=fp, bands=bands,
                                        hosts={_asin(33): 2})
                self.assertEqual(ours, wf03)
        pools = {o["pool"] for o in ours}
        self.assertTrue({"first-party", "ranking-sniper", "rewrite-queue",
                         "demand", "supply-random"} <= pools)
        picked = [o["asin"] for o in ours]
        # #9199: first-party も素材ゼロなら待たせ、上限 2 件の枠は次の ASIN に回す
        self.assertEqual(picked[:2], [_asin(61), _asin(62)])
        self.assertNotIn(_asin(60), picked)
        self.assertNotIn(_asin(31), picked)  # unfetched + host 不足は defer
        self.assertIn(_asin(33), picked)  # unfetched でも host 2 件あれば残る

    def test_first_party_waits_for_third_party_sources(self):
        # #9199: thin / unfetched の first-party は非販売ソースが 2 件揃うまで待たせる。
        # 安全弁 (全候補 defer) が働いても first-party の待ちは解除しない。
        fp = [_asin(60), _asin(61), _asin(62), _asin(63)]
        bands = {_asin(60): "thin", _asin(61): "unfetched", _asin(62): "thin"}
        for seed in ("1", "12345"):
            with self.subTest(seed=seed):
                wf03, ours = self._both(seed, first_party=fp, bands=bands,
                                        hosts={_asin(62): 2})
                self.assertEqual(ours, wf03)
                fp_picked = [o["asin"] for o in ours if o["pool"] == "first-party"]
                self.assertEqual(fp_picked, [_asin(62), _asin(63)])
        valve = {_asin(n): "zero" for n in range(1, 60)}
        valve[_asin(60)] = "thin"
        wf03, ours = self._both(first_party=[_asin(60)], bands=valve)
        self.assertEqual(ours, wf03)
        self.assertGreater(len(ours), 1)  # 安全弁は働く
        self.assertNotIn(_asin(60), [o["asin"] for o in ours])

    def test_all_deferred_valve_ignores_first_party(self):
        bands = {_asin(n): "zero" for n in range(1, 60)}
        wf03, ours = self._both(first_party=[_asin(60)], bands=bands)
        self.assertEqual(ours, wf03)
        self.assertGreater(len(ours), 1)  # 安全弁で defer が無効化される

    def test_first_party_waits_for_amazon_data(self):
        # #9155: 商品データの無い first-party は待たせ、上限 2 件の枠は次の ASIN に回す。
        # miss だけ記録された snapshot (item 無し) もデータ無し扱い。
        fp = [_asin(60), _asin(61), _asin(62), _asin(63)]
        for seed in ("1", "12345"):
            with self.subTest(seed=seed):
                wf03, ours = self._both(seed, first_party=fp, no_amazon={_asin(60), _asin(62)})
                self.assertEqual(ours, wf03)
                fp_picked = [o["asin"] for o in ours if o["pool"] == "first-party"]
                self.assertEqual(fp_picked, [_asin(61), _asin(63)])
                self.assertNotIn(_asin(60), [o["asin"] for o in ours])

    def test_first_party_skips_genre_mismatch(self):
        # #9155: ジャンル不一致の first-party は外し、上限 2 件の枠は次の ASIN に回す。
        fp = [_asin(60), _asin(61), _asin(62), _asin(63)]
        for seed in ("1", "12345"):
            with self.subTest(seed=seed):
                wf03, ours = self._both(seed, first_party=fp, off_genre={_asin(60)},
                                        no_amazon={_asin(62)})
                self.assertEqual(ours, wf03)
                fp_picked = [o["asin"] for o in ours if o["pool"] == "first-party"]
                self.assertEqual(fp_picked, [_asin(61), _asin(63)])
                self.assertNotIn(_asin(60), [o["asin"] for o in ours])

    def test_every_pool_excludes_genre_mismatch_and_blocklist(self):
        # #9155: ranking-sniper 経由 (2026-07-16〜19) のように入口のゲートを素通りしても、
        # pick で全プールから外す。rewrite は上限 2 件で切る前に外す (枠を占有させない)。
        off_genre = {_asin(2), _asin(51), _asin(10)}  # ranking / rewrite / keyword
        blocked = {_asin(31), _asin(52), _asin(11), _asin(60)}  # ranking / rewrite / keyword / first-party
        fp = [_asin(60), _asin(61)]
        for seed in ("1", "12345"):
            with self.subTest(seed=seed):
                wf03, ours = self._both(seed, first_party=fp, off_genre=off_genre,
                                        blocked=blocked)
                self.assertEqual(ours, wf03)
                picked = [o["asin"] for o in ours]
                for a in off_genre | blocked:
                    self.assertNotIn(a, picked)
                self.assertEqual([o["asin"] for o in ours if o["pool"] == "first-party"],
                                 [_asin(61)])
                self.assertIn(_asin(5), [o["asin"] for o in ours if o["pool"] == "ranking-sniper"])
                # rewrite 候補 50/51/52/5 のうち 51/52 は除外、5 は ranking 側 → 50 だけ
                self.assertEqual([o["asin"] for o in ours if o["pool"] == "rewrite-queue"],
                                 [_asin(50)])

    def test_without_first_party_pool_file(self):
        wf03, ours = self._both(first_party=None)
        self.assertEqual(ours, wf03)
        self.assertNotIn("first-party", {o["pool"] for o in ours})


class SelectCandidatesTest(unittest.TestCase):
    def test_waiting_rewrite_does_not_take_rewrite_slot(self):
        # navi-brain#117: 待ちの書き直しは上限 (rewrite_cap) で切る前に外す。
        # 後で外すと先頭の待ちが枠を占有し、書き直しが回らない
        waiting = {_asin(50)}
        scorer = types.SimpleNamespace(score_asin=lambda a: a,
                                       should_defer=lambda r: r in waiting)
        with contextlib.redirect_stdout(open(os.devnull, "w", encoding="utf-8")):
            out = article_pick.select_candidates(
                [], set(), [], [], [_asin(50), _asin(51), _asin(52)], "s", scorer,
                rewrite_cap=2)
        self.assertEqual([o["asin"] for o in out if o["pool"] == "rewrite-queue"],
                         [_asin(51), _asin(52)])

    def test_scorer_failure_does_not_stop_pick(self):
        broken = types.SimpleNamespace(score_asin=lambda a: 1 / 0, should_defer=lambda r: True)
        with contextlib.redirect_stdout(open(os.devnull, "w", encoding="utf-8")):
            out = article_pick.select_candidates(
                [{"asin": _asin(1)}], set(), [], [], None, "s", broken)
        self.assertEqual(out, [{"asin": _asin(1), "pool": "", "source_keyword": None,
                               "priority_score": None, "priority_breakdown": None,
                               "character": None}])

    def test_genre_check_failure_does_not_stop_pick(self):
        # 判定不能・判定の例外は通す (fail-open)。pick を止めない。
        def boom(a):
            raise RuntimeError("broken snapshot")
        with contextlib.redirect_stdout(open(os.devnull, "w", encoding="utf-8")):
            out = article_pick.select_candidates(
                [{"asin": _asin(1)}, {"asin": _asin(2)}], set(), [], [], None, "s",
                genre_flagged=boom, blocked={_asin(2)})
        self.assertEqual([o["asin"] for o in out], [_asin(1)])

    def test_waiting_first_party_does_not_shut_out_the_same_product(self):
        # 待ちの 60 と同じ商品の 1 は、60 が選ばれないこの回に書いてよい (navi-brain#303)
        claimed = set()
        def same(a):
            return _asin(60) if a == _asin(1) and _asin(60) in claimed else None
        same.claim = claimed.add
        with contextlib.redirect_stdout(open(os.devnull, "w", encoding="utf-8")):
            out = article_pick.select_candidates(
                [], set(), [_asin(1), _asin(1)], [_asin(60)], None, "s",
                has_amazon_item=lambda a: a != _asin(60), same_product=same)
        self.assertEqual([o["asin"] for o in out], [_asin(1)])

    def test_blocklisted_first_party_is_not_reported_as_waiting(self):
        # blocklist 済みは商品データも消してあるので、「データ待ち」には数えない
        # (待っても取得されない。除外の行に出す)。
        import io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            out = article_pick.select_candidates(
                [], set(), [], [_asin(60), _asin(61), _asin(62)], None, "s",
                has_amazon_item=lambda a: a == _asin(62), blocked={_asin(60)})
        self.assertEqual([o["asin"] for o in out], [_asin(62)])
        log = buf.getvalue()
        self.assertIn(f"first-party waiting for amazon data (#9155): 1 ['{_asin(61)}']", log)
        self.assertIn(f"excluded at pick, blocklist (#9155): 1 ['{_asin(60)}']", log)

    def test_load_blocklist(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "b.json")
            self.assertEqual(article_pick.load_blocklist(p), set())  # 無ければ空
            with open(p, "w", encoding="utf-8") as f:
                f.write("{broken")
            with open(os.devnull, "w", encoding="utf-8") as null, \
                    contextlib.redirect_stdout(null), contextlib.redirect_stderr(null):
                self.assertEqual(article_pick.load_blocklist(p), set())  # 壊れていれば空
            with open(p, "w", encoding="utf-8") as f:
                json.dump({"blocked": [{"asin": _asin(1)}, {"reason": "no asin"}, "x"]}, f)
            self.assertEqual(article_pick.load_blocklist(p), {_asin(1)})

    def test_load_quarantine(self):
        """#11311: 退避中 (人のレビュー待ち) の ASIN。無い・壊れていれば空。"""
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "q.json")
            self.assertEqual(article_pick.load_quarantine(p), set())
            with open(p, "w", encoding="utf-8") as f:
                f.write("{broken")
            with open(os.devnull, "w", encoding="utf-8") as null, \
                    contextlib.redirect_stdout(null), contextlib.redirect_stderr(null):
                self.assertEqual(article_pick.load_quarantine(p), set())
            with open(p, "w", encoding="utf-8") as f:
                json.dump({"_doc": "x", "candidates": [
                    {"asin": _asin(2), "ratio": 1.5}, {"reason": "no asin"}, "x"]}, f)
            self.assertEqual(article_pick.load_quarantine(p), {_asin(2)})
            # 配列欄が null・dict でない最上位でも止めない
            for bad in ({"candidates": None}, {"candidates": "x"}, [1, 2]):
                with open(p, "w", encoding="utf-8") as f:
                    json.dump(bad, f)
                self.assertEqual(article_pick.load_quarantine(p), set())
                with open(p, "w", encoding="utf-8") as f:
                    json.dump({"blocked": None} if isinstance(bad, dict) else bad, f)
                self.assertEqual(article_pick.load_blocklist(p), set())

    def test_pick_from_repo_excludes_quarantined(self):
        """#11311: pick_from_repo は blocklist と退避中の両方を blocked に渡す。"""
        captured = {}

        def fake_select(*args, **kw):
            captured.update(kw)
            return []

        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "data", "raw"))
            with open(os.path.join(tmp, "data", "raw", "amazon.json"), "w",
                      encoding="utf-8") as f:
                json.dump({"items": []}, f)
            cwd = os.getcwd()
            os.chdir(tmp)
            try:
                with mock.patch.object(article_pick, "select_candidates", fake_select), \
                        mock.patch.object(article_pick, "load_blocklist",
                                          return_value={_asin(1)}), \
                        mock.patch.object(article_pick, "load_quarantine",
                                          return_value={_asin(2)}), \
                        mock.patch.dict(os.environ, {"JULES_RECENT_SESSIONS": "",
                                                     "CLOSED_ARTICLE_PRS": ""}), \
                        open(os.devnull, "w", encoding="utf-8") as null, \
                        contextlib.redirect_stdout(null), contextlib.redirect_stderr(null):
                    article_pick.pick_from_repo(set(), "seed")
            finally:
                os.chdir(cwd)
        self.assertEqual(captured["blocked"], {_asin(1), _asin(2)})


class RecentlyFailedTest(unittest.TestCase):
    """#9239: マージされずに close された記事 PR の ASIN を、しばらく pick に戻さない。"""

    def setUp(self):
        import datetime as dt
        self.dt = dt
        self.now = dt.datetime(2026, 10, 9, 12, 0, tzinfo=dt.timezone.utc)

    def _ago(self, days):
        return (self.now - self.dt.timedelta(days=days)).isoformat().replace("+00:00", "Z")

    def test_single_close_cools_down_then_returns(self):
        rows = [{"title": "feat(article): add article JSON for B0FYCTJF5Z", "closedAt": self._ago(1)},
                {"title": "Add article JSON for B0OLDCLOSE", "closedAt": self._ago(20)}]
        cooling, stuck = article_pick.recently_failed(rows, self.now)
        self.assertEqual(cooling, {"B0FYCTJF5Z"})  # 14 日を過ぎた B0OLDCLOSE は戻す
        self.assertEqual(stuck, set())

    def test_lowercase_title_and_material_refresh(self):
        rows = [{"title": "Add article JSON for b0h11r2ft2 (3D魔法ペイント)", "closedAt": self._ago(2)}]
        cooling, _ = article_pick.recently_failed(rows, self.now)
        self.assertEqual(cooling, {"B0H11R2FT2"})
        # close の後に事前収集を取り直していれば、素材が変わったので待たせない
        fresh = lambda a: self.now - self.dt.timedelta(days=1)  # noqa: E731
        cooling, _ = article_pick.recently_failed(rows, self.now, fresh)
        self.assertEqual(cooling, set())

    def test_repeated_closes_are_stuck_until_material_changes(self):
        rows = [{"title": "Add article JSON for B0FYCTJF5Z", "closedAt": self._ago(d)}
                for d in (0, 1, 25)]
        before = lambda a: self.now - self.dt.timedelta(days=3)  # noqa: E731
        cooling, stuck = article_pick.recently_failed(rows, self.now, before)
        self.assertEqual(stuck, {"B0FYCTJF5Z"})
        self.assertEqual(cooling, set())
        # 最後の close の後に取り直していれば戻す (B0C6THPT89 の実例)
        after = lambda a: self.now + self.dt.timedelta(minutes=1)  # noqa: E731
        self.assertEqual(article_pick.recently_failed(rows, self.now, after), (set(), set()))
        # 窓 (30 日) の外の close は数えない
        old = [{"title": "Add article JSON for B0AAAAAAAA", "closedAt": self._ago(d)}
               for d in (31, 40)]
        self.assertEqual(article_pick.recently_failed(old, self.now), (set(), set()))

    def test_non_article_prs_are_not_counted(self):
        # #14098: 重複した書き直しの予約 PR を閉じただけで、題に並んだ 11 商品が止まった
        rows = [{"title": "chore(rewrite): idle-fill rewrite of B0D93GZT3W,B0FJ759242 (#812)",
                 "closedAt": self._ago(1)},
                {"title": "data: refresh B0DATA0001", "closedAt": self._ago(1)},
                {"title": "fix(prices): B0FIX00001 の価格", "closedAt": self._ago(1)}]
        self.assertEqual(article_pick.recently_failed(rows * 2, self.now), (set(), set()))
        for title in ("feat(article): add article JSON for B0FYCTJF5Z", "Add article for B0FYCTJF5Z",
                      "article: create 2026-10-31-B0FYCTJF5Z.json", "[k8-writer] 記事生成: B0FYCTJF5Z",
                      "[k8-writer] 不合格: B0FYCTJF5Z"):
            cooling, _ = article_pick.recently_failed([{"title": title, "closedAt": self._ago(1)}], self.now)
            self.assertEqual(cooling, {"B0FYCTJF5Z"}, title)

    def test_exclude_reads_file_and_is_fail_open(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "closed.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump([{"title": "Add article JSON for B0FYCTJF5Z", "closedAt": self._ago(1)}], f)
            out = article_pick.exclude_recently_failed({"B0EXISTING"}, path=path, now=self.now)
            self.assertEqual(out, {"B0EXISTING", "B0FYCTJF5Z"})
            # 指定無し・読めないファイルは除外しない
            self.assertEqual(article_pick.exclude_recently_failed({"B0X"}, path=""), {"B0X"})
            self.assertEqual(article_pick.exclude_recently_failed(
                {"B0X"}, path=os.path.join(tmp, "missing.json")), {"B0X"})


class FailingSessionsTest(unittest.TestCase):
    """#9410: 同じ ASIN の session が続けて FAILED なら pick から外す。"""

    def setUp(self):
        import datetime as dt
        self.dt = dt
        self.now = dt.datetime(2026, 10, 12, 12, 0, tzinfo=dt.timezone.utc)

    def _s(self, asin, state, hours_ago, title=None):
        created = self.now - self.dt.timedelta(hours=hours_ago)
        return {"id": "1", "title": title or f"[wf03] 記事生成: {asin}",
                "state": state, "createTime": created.isoformat()}

    def test_three_failed_in_a_row_is_excluded(self):
        rows = [self._s("B00JP15EE2", "FAILED", h) for h in (1, 26, 50)]
        rows += [self._s("B00IUD8SFI", "FAILED", h) for h in (14, 26)]  # 2 回はまだ外さない
        self.assertEqual(article_pick.failing_sessions(rows, self.now), {"B00JP15EE2"})

    def test_empty_completed_is_not_counted(self):
        # 空振り (COMPLETED で PR 無し) は数えない。FAILED の間に挟まれば連続も切れる
        rows = [self._s("B0DJNNHSCB", "COMPLETED", h) for h in (1, 10, 20)]
        rows += [self._s("B0AAAAAAAA", s, h) for s, h in
                 (("FAILED", 1), ("FAILED", 5), ("COMPLETED", 9), ("FAILED", 13))]
        self.assertEqual(article_pick.failing_sessions(rows, self.now), set())

    def test_newest_session_decides(self):
        # 3 回 FAILED のあとに作り直した session が走っている・終わったなら外さない
        failed = [self._s("B0AAAAAAAA", "FAILED", h) for h in (5, 10, 15)]
        for state in ("IN_PROGRESS", "COMPLETED", None):
            rows = failed + [self._s("B0AAAAAAAA", state, 1)]
            self.assertEqual(article_pick.failing_sessions(rows, self.now), set())

    def test_window_and_other_sessions_are_ignored(self):
        # 窓 (72h) の外の FAILED は数えない = 古い FAILED が出れば試し直しになる
        rows = [self._s("B0AAAAAAAA", "FAILED", h) for h in (1, 30, 73)]
        # 題名に ASIN が無い旧 session・記事生成以外の session・壊れた行
        rows += [self._s("", "FAILED", h, title="[wf03] 記事生成: 商品深掘りガイド") for h in (1, 2, 3)]
        rows += [self._s("", "FAILED", h, title="[wf14] narrative: B0BBBBBBBB") for h in (1, 2, 3)]
        rows += [None, {"title": "[wf03] 記事生成: B0CCCCCCCC", "state": "FAILED"}]
        self.assertEqual(article_pick.failing_sessions(rows, self.now), set())

    def test_exclude_reads_file_and_is_fail_open(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "sessions.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump([self._s("B00JP15EE2", "FAILED", h) for h in (1, 2, 3)], f)
            out = article_pick.exclude_failing_sessions({"B0EXISTING"}, path=path, now=self.now)
            self.assertEqual(out, {"B0EXISTING", "B00JP15EE2"})
            # 指定無し・読めないファイル (ゲートの fallback・手動起動) は除外しない
            self.assertEqual(article_pick.exclude_failing_sessions({"B0X"}, path=""), {"B0X"})
            self.assertEqual(article_pick.exclude_failing_sessions(
                {"B0X"}, path=os.path.join(tmp, "missing.json")), {"B0X"})
            for broken in ("3", "{not json"):
                with open(path, "w", encoding="utf-8") as f:
                    f.write(broken)
                self.assertEqual(article_pick.exclude_failing_sessions({"B0X"}, path=path), {"B0X"})

    def test_gate_output_feeds_the_pick(self):
        # jules_quota_gate.write_sessions の出力をそのまま読める (API の createTime は Z 付き・ナノ秒)
        import jules_quota_gate
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "sessions.json")
            jules_quota_gate.write_sessions(path, [
                {"id": str(i), "title": "[wf03] 記事生成: B00JP15EE2", "state": "FAILED",
                 "createTime": f"2026-10-12T0{i}:00:00.123456789Z", "prompt": "x" * 100}
                for i in range(3)])
            with open(path, encoding="utf-8") as f:
                self.assertNotIn("prompt", f.read())
            out = article_pick.exclude_failing_sessions(set(), path=path, now=self.now)
            self.assertEqual(out, {"B00JP15EE2"})


if __name__ == "__main__":
    unittest.main()
