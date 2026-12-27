"""faq_kilo_writer と、generate_faq_seo の kilo 書き手・gemma への戻りのテスト。"""
from __future__ import annotations

import json
import pathlib
import tempfile
import unittest
from unittest import mock

import requests

from scripts import faq_kilo_writer as kw
from scripts import generate_faq_seo as gen
from scripts._seo_sidecar import load_sidecar

SOURCE = "対象年齢は3歳以上です。LEDが光り、全32ピースで価格は1,200円。長さ約42cmのロッドです。"


def _qa(n=3, tag="案"):
    kinds = ["どんな場面で遊べますか？", "似た商品との違いは何ですか？", "箱には何が入っていますか？", "音は出ますか？"]
    return [{"question": f"{tag}は{kinds[i]}", "answer": "きょうだいで順番に回しながら遊べるので、雨の日の室内でも盛り上がります。"} for i in range(n)]


class CleanTextTest(unittest.TestCase):
    def test_accepts_words_and_numbers_from_the_article(self):
        self.assertTrue(kw.is_clean_text("LEDが光る３２ピース。1つで遊べます〜♪", SOURCE))
        self.assertTrue(kw.is_clean_text("1200円の約42㎝", SOURCE))

    def test_rejects_english_not_in_the_article(self):
        self.assertFalse(kw.is_clean_text("多人数で simultaneous play を求めるなら", SOURCE))

    def test_rejects_numbers_not_in_the_article(self):
        self.assertFalse(kw.is_clean_text("5歳から遊べます", SOURCE))

    def test_kanji_counts_match_digits(self):
        self.assertTrue(kw.is_clean_text("2人で3つの遊び", "二人で遊べて、遊び方は三つです"))
        self.assertFalse(kw.is_clean_text("4人で遊べます", "十四人の仲間"))

    def test_part_of_an_article_word_is_not_enough(self):
        self.assertFalse(kw.is_clean_text("play する", "playset です"))

    def test_rejects_foreign_characters(self):
        for text in ("这个玩具", "장난감です", "игрушкаです"):
            self.assertFalse(kw.is_clean_text(text, SOURCE), text)

    def test_rejects_urls_and_markup(self):
        for text in ("https://example.com を見て", "<b>楽しい</b>", "`楽しい`"):
            self.assertFalse(kw.is_clean_text(text, SOURCE + text.replace("<", "").replace("`", "")), text)

    def test_drops_warning_questions_only(self):
        items = [
            {"question": "遊ぶ際の注意点は？", "answer": "指を挟まないようにしてください。"},
            {"question": "音に注意が向く遊びですか？", "answer": "光と音で楽しく遊べます。"},
        ]
        self.assertEqual([i["question"] for i in kw.clean_faq(items, SOURCE)], ["音に注意が向く遊びですか？"])


class _Stream:
    def __init__(self, body, status=200, chunks=None):
        self._chunks = chunks if chunks is not None else [json.dumps(body).encode("utf-8")]
        self.status_code = status

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"status {self.status_code}", response=self)

    def iter_content(self, chunk_size=None):
        return iter(self._chunks)


def _kilo(obj, finish="stop"):
    content = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False)
    return _Stream({"choices": [{"message": {"content": content}, "finish_reason": finish}]})


class _KiloSession:
    def __init__(self, responses):
        self._responses = list(responses)
        self.prompts = []
        self.timeouts = []

    def post(self, url, json=None, timeout=None, stream=None):
        self.timeouts.append(timeout)
        self.prompts.append(json["messages"][0]["content"])
        r = self._responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


class AskKiloTest(unittest.TestCase):
    def _ask(self, responses, **kw_):
        return kw.ask_kilo("p", _KiloSession(responses), sleeper=lambda s: None, **kw_)

    def test_reads_json_inside_code_fence(self):
        self.assertEqual(self._ask([_kilo('```json\n{"faq": []}\n```')]), {"faq": []})

    def test_retries_once(self):
        self.assertEqual(self._ask([requests.ConnectionError("x"), _kilo({"a": 1})]), {"a": 1})

    def test_gives_up(self):
        for bad in (_Stream({}, status=500), _kilo(""), _kilo("cut {\"a\": 1}", finish="length"), _kilo("[1]"), _Stream({})):
            with self.assertRaises(kw.KiloError):
                self._ask([bad, bad])

    def test_does_not_retry_when_refused(self):
        s = _KiloSession([_Stream({}, status=429)])
        with self.assertRaises(kw.KiloError):
            kw.ask_kilo("p", s, sleeper=lambda _: None)
        self.assertEqual(len(s.prompts), 1)

    def test_waits_for_the_whole_answer(self):
        # 相手は書き終わってから一度に返す。最初の 1 バイトを 1 回の上限より短く切らない (2026-12-27)
        s = _KiloSession([_kilo({"a": 1})])
        kw.ask_kilo("p", s, sleeper=lambda _: None)
        self.assertGreaterEqual(s.timeouts[0][1], kw.KILO_CALL_SECONDS)

    def test_does_not_retry_after_a_long_wait(self):
        s = _KiloSession([requests.ReadTimeout("slow"), _kilo({"a": 1})])
        now = iter([0, 0, 150, 150, 150, 150, 150])
        with self.assertRaises(kw.KiloError):
            kw.ask_kilo("p", s, sleeper=lambda _: None, clock=lambda: next(now))
        self.assertEqual(len(s.prompts), 1)

    def test_total_time_is_limited_even_if_bytes_keep_coming(self):
        now = iter(range(0, 100000, 100))
        slow = lambda: _Stream(None, chunks=[b" "] * 50)  # noqa: E731
        with self.assertRaisesRegex(kw.KiloError, "timed out"):
            self._ask([slow(), slow()], clock=lambda: next(now))


class _Resp:
    def __init__(self, inner):
        self._inner = inner

    def raise_for_status(self):
        pass

    def json(self):
        return {"response": json.dumps(self._inner, ensure_ascii=False)}


class _Gemma:
    """読者役には感想を、書き手としては FAQ を返す。"""

    def __init__(self, review=None):
        self.review = review
        self.writes = 0
        self.reviews = 0

    def post(self, url, json=None, timeout=None):
        if json["prompt"].startswith("あなたは、おもちゃを探して"):
            self.reviews += 1
            if isinstance(self.review, Exception):
                raise self.review
            return _Resp(self.review or {"comments": [{"question": "q", "verdict": "add", "reason": "r"}]})
        self.writes += 1
        return _Resp({"faq": _qa(3, "手元"), "meta_description": "あ" * 100})


class RunWithKiloTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        for d in ("articles", "history", "suggest"):
            (self.root / d).mkdir()
        p = mock.patch.object(gen.official_howto, "load", return_value=None)
        p.start()
        self.addCleanup(p.stop)

    def _article(self, asin):
        (self.root / "articles" / f"2026-01-01-{asin}.json").write_text(
            json.dumps({"title": "テスト商品", "narrative": {"lead": SOURCE}, "faq": []}, ensure_ascii=False), encoding="utf-8")

    def _run(self, kilo, gemma, **kwargs):
        return gen.run(
            self.root / "articles", history_dir=self.root / "history", suggest_dir=self.root / "suggest",
            answerability_path=self.root / "audit.json", session=gemma, kilo_session=kilo,
            sleeper=lambda s: None, writer="kilo", **kwargs)

    def _sidecar(self, asin="AAAAAAAAAA"):
        return load_sidecar(self.root / "articles" / f"2026-01-01-{asin}.seo.json")

    def test_writes_the_revised_version(self):
        self._article("AAAAAAAAAA")
        gemma = _Gemma()
        s = self._run(_KiloSession([
            _kilo({"faq": _qa(3, "初稿"), "meta_description": "い" * 100}),
            _kilo({"faq": _qa(4, "改稿")}),
        ]), gemma)
        self.assertEqual(s["writers"], {"kilo+reader": 1})
        self.assertEqual((gemma.reviews, gemma.writes), (1, 0))
        sc = self._sidecar()
        self.assertTrue(sc["faq_extended"][0]["question"].startswith("改稿"))
        self.assertEqual(sc["meta_description_optimized"], "い" * 100)  # 直した版に無ければ初稿のもの
        self.assertEqual(sc["faq_writer"], "kilo+reader")

    def test_keeps_the_draft_when_the_reader_or_the_revision_fails(self):
        for i, (review, tail) in enumerate([
            (requests.ConnectionError("x"), []),
            (None, [requests.ConnectionError("x")] * 2),
            (None, [_kilo({"faq": _qa(1)})]),
        ]):
            asin = f"AAAAAAAAA{i}"
            self._article(asin)
            s = self._run(_KiloSession([_kilo({"faq": _qa(3, "初稿"), "meta_description": "い" * 100}), *tail]), _Gemma(review))
            self.assertEqual(s["writers"], {"kilo": 1})
            self.assertTrue(self._sidecar(asin)["faq_extended"][0]["question"].startswith("初稿"))

    def test_falls_back_to_gemma_and_stops_calling_kilo(self):
        for c in "ABC":
            self._article(c * 10)
        kilo = _KiloSession([requests.ConnectionError("x")] * 4)  # 2 記事 x 2 回。3 記事目は呼ばない
        with mock.patch("builtins.print") as out:
            s = self._run(kilo, _Gemma())
        self.assertEqual((s["writers"], s["errors"], len(kilo.prompts)), ({"gemma": 3}, 0, 4))
        self.assertTrue(any("::warning::" in str(c) for c in out.call_args_list))
        self.assertEqual(self._sidecar("C" * 10)["faq_writer"], "gemma")

    def test_unusable_output_falls_back(self):
        self._article("AAAAAAAAAA")
        bad = _kilo({"faq": [{"question": "遊び方は simultaneous？", "answer": "みんなで simultaneous に遊べるのでとても楽しいです。"}]})
        s = self._run(_KiloSession([bad, bad]), _Gemma())
        self.assertEqual(s["writers"], {"gemma": 1})

    def test_draft_without_faq_goes_straight_to_gemma(self):
        self._article("AAAAAAAAAA")
        gemma = _Gemma()
        s = self._run(_KiloSession([_kilo({"faq": None})]), gemma)
        self.assertEqual((s["writers"], gemma.reviews, gemma.writes), ({"gemma": 1}, 0, 1))

    def test_unclean_meta_is_not_written(self):
        self._article("AAAAAAAAAA")
        r = {"faq": _qa(3), "meta_description": "い" * 90 + " simultaneous"}
        self._run(_KiloSession([_kilo(r), _kilo(r)]), _Gemma())
        self.assertNotIn("meta_description_optimized", self._sidecar())

    def test_time_budget_hands_the_rest_to_gemma(self):
        self._article("AAAAAAAAAA")
        now = iter([0.0, gen.KILO_BUDGET_SECONDS + 1])
        kilo = _KiloSession([])
        s = self._run(kilo, _Gemma(), clock=lambda: next(now))
        self.assertEqual((s["writers"], kilo.prompts), ({"gemma": 1}, []))

    def test_search_console_words_never_leave_the_machine(self):
        asin = "AAAAAAAAAA"
        self._article(asin)
        page = f"https://navi.omcha.jp/products/{asin.lower()}/"
        (self.root / "history" / "2026-W01.json").write_text(json.dumps({
            "by_page": [{"page": page, "impressions": 100, "clicks": 1, "ctr": 0.01, "position": 5}],
            "by_combo": [{"page": page, "query": "ひみつの検索語", "impressions": 100, "clicks": 1, "ctr": 0.01, "position": 5}],
        }, ensure_ascii=False), encoding="utf-8")
        (self.root / "audit.json").write_text(json.dumps(
            {"pages": [{"asin": asin, "queries": [{"missing_aspects": ["ひみつの観点"]}]}]}, ensure_ascii=False), encoding="utf-8")
        (self.root / "suggest" / f"{asin}.json").write_text(
            json.dumps({"suggestions": [{"query": "公開の検索候補"}]}, ensure_ascii=False), encoding="utf-8")
        seen = []

        class Spy(_Gemma):
            def post(self, url, json=None, timeout=None):
                seen.append(json["prompt"])
                return super().post(url, json=json, timeout=timeout)

        kilo = _KiloSession([_kilo({"faq": _qa(3)}), _kilo({"faq": _qa(3)})])
        self._run(kilo, Spy())
        self.assertEqual(len(kilo.prompts), 2)
        for p in kilo.prompts + seen:  # 読者役の感想も Kilo に渡るので、読者役にも見せない
            self.assertIn("公開の検索候補", p)
            self.assertNotIn("ひみつ", p)
        # gemma に戻ったときは、今まで通り手元だけで使う (上の確認が空振りでないこと)
        seen.clear()
        (self.root / "articles" / f"2026-01-01-{asin}.seo.json").unlink()
        self._run(_KiloSession([requests.ConnectionError("x")] * 2), Spy())
        self.assertIn("ひみつの検索語", seen[0])
        self.assertIn("ひみつの観点", seen[0])


if __name__ == "__main__":
    unittest.main()
