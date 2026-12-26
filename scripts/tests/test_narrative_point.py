import pathlib
import sys
import unittest

import jinja2

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from narrative_point import classify, narrative_point  # noqa: E402

TEMPLATE = pathlib.Path(__file__).resolve().parents[1] / "templates" / "post.md.j2"
BODY = "本品は光る前輪を備えた子ども向けモデルです。"
QUESTION = "実際の遊びの中で、どのように活用できるのでしょうか。"


class ClassifyTest(unittest.TestCase):
    def test_preambles(self):
        for text in (
            QUESTION,
            "スクイーズ選びで迷うのは素材の違いではないでしょうか。",
            "実際の遊び心地や購入者の評価がどうかも、購入前に確かめておきたいポイントです。",
            "安全面や対象年齢の条件は事前に押さえておきたいところです。",
            "小さなパーツの取り扱いに不安を感じる保護者の方も多いはずです。",
            "「贈り物として選んでも本当に喜ばれるか心配」と感じる方もいるはずです。",
            "実際の家庭学習で子供が飽きずに取り組めるかが課題になります。",
            "贈り物として選ぶ場合、見た目の華やかさは大切な判断軸になります。",
        ):
            with self.subTest(text=text):
                self.assertEqual(classify(text), "preamble")

    def test_answers(self):
        for text in (
            BODY,
            "本品が選ばれる理由は、通電させて解くというギミックの新しさにあります。",
            "贈り物としての強みは、手頃な価格と存在感の両立です。",
            "対象年齢は3歳以上と設定されています。",
        ):
            with self.subTest(text=text):
                self.assertEqual(classify(text), "body")


class NarrativePointTest(unittest.TestCase):
    def test_question_first_picks_second(self):
        self.assertEqual(narrative_point([QUESTION, BODY]), (1, 0))

    def test_answer_first_picks_first(self):
        self.assertEqual(narrative_point([BODY, QUESTION]), (0, None))

    def test_two_questions_decorate_nothing(self):
        self.assertEqual(narrative_point([QUESTION, QUESTION, BODY]), (None, None))

    def test_unsure_first_decorates_nothing(self):
        text = "同じ価格帯の関連商品と迷う場合は、好みと遊びの種類で整理できます。"
        self.assertEqual(narrative_point([text, BODY]), (None, None))

    def test_single_string_or_empty_is_untouched(self):
        for value in (BODY, [BODY], [], None, ["", BODY]):
            with self.subTest(value=value):
                self.assertEqual(narrative_point(value), (None, None))

    def test_markdown_block_or_multiline_is_not_wrapped(self):
        for text in ("- 箇条書き", "## 見出し", "> 引用", "1. 番号", "一行目\n二行目", "<div>x</div>"):
            with self.subTest(text=text):
                self.assertEqual(narrative_point([text, BODY]), (None, None))
                self.assertEqual(narrative_point([QUESTION, text]), (None, None))


class TemplateMacroTest(unittest.TestCase):
    def _render(self, value, with_helper=True):
        src = TEMPLATE.read_text(encoding="utf-8")
        start = src.index("{%- macro narrative_section(v)")
        end = src.index("{%- endmacro -%}", start) + len("{%- endmacro -%}")
        env = jinja2.Environment()
        if with_helper:
            env.globals["narrative_point"] = narrative_point
        return env.from_string(src[start:end] + "{{ narrative_section(v) }}").render(v=value)

    def test_wraps_without_changing_text(self):
        value = [QUESTION, BODY, "三つ目です。"]
        out = self._render(value)
        self.assertIn(f'<span class="nar-lead">{QUESTION}</span>', out)
        self.assertIn(f'<span class="nar-point">{BODY}</span>', out)
        stripped = out
        for tag in ('<span class="nar-lead">', '<span class="nar-point">', "</span>"):
            stripped = stripped.replace(tag, "")
        self.assertEqual(stripped, self._render(value, with_helper=False))

    def test_string_section_unchanged(self):
        self.assertEqual(self._render(BODY), BODY)


if __name__ == "__main__":
    unittest.main()
