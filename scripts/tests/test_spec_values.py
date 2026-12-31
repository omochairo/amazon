"""仕様欄の値 (quality_gate.check_spec_placeholder / check_spec_unit_vs_amazon)。

固定すること:
  - 「XXmm」のような書きかけの値は不合格。型番の中の X は拾わない
  - 数が同じで cm / mm が Amazon と違う物は減点だけ (Amazon の側が誤っていることもあるため)
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import quality_gate  # noqa: E402


class SpecPlaceholderTest(unittest.TestCase):
    def _run(self, specs):
        return quality_gate.check_spec_placeholder({"technical_specs": specs})

    def test_placeholder_fails(self):
        for specs in ({"dimensions": {"height": "XXmm"}}, {"weight": "XXg"}, {"origin": "XX"},
                      {"other": ["対象年齢3歳", "XX cm"]}, {"weight": "約ＸＸg"},
                      {"other": ["XX×XX×XXmm"]}):
            self.assertFalse(self._run(specs).passed, specs)

    def test_real_values_pass(self):
        for specs in (None, {}, {"dimensions": None}, {"dimensions": {"height": "45mm"}},
                      {"other": ["型番 XX-120", "サイズ XXL", "X"]}):
            self.assertTrue(self._run(specs).passed, specs)


class SpecUnitTest(unittest.TestCase):
    def _run(self, dims, feature):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td) / "B000000000"
            d.mkdir()
            (d / "amazon.json").write_text(
                json.dumps({"asin": "B000000000", "item": {"title": "x", "features": [feature]}}, ensure_ascii=False),
                encoding="utf-8")
            return quality_gate.check_spec_unit_vs_amazon(
                {"product": {"asin": "B000000000"}, "technical_specs": {"dimensions": dims}}, per_asin_root=td)

    def test_same_number_other_unit_warns(self):
        r = self._run({"height": "31.2mm", "width": "24.5mm"}, "盤(広げた状態)W24.5×H31.2×D0.2cm")
        self.assertTrue(r.passed)
        self.assertEqual(r.score, quality_gate.SPEC_UNIT_MISMATCH_SCORE)

    def test_broken_shapes_do_not_raise(self):
        for specs in (["30cm"], "30cm", {"dimensions": "30cm"}, None):
            data = {"product": {"asin": "B000000000"}, "technical_specs": specs}
            self.assertEqual(quality_gate.check_spec_unit_vs_amazon(data).score, 1.0)

    def test_ok(self):
        for dims, feature in (
            ({"height": "31.2cm"}, "W24.5×H31.2×D0.2cm"),
            ({"height": "312mm"}, "W24.5×H31.2×D0.2cm"),
            ({"height": "5mm"}, "コマ 5cm"),
            ({"height": "30mm"}, "ひも 30cm、球 30mm"),
            ({"width": "400mm", "depth": "40mm"}, "幅 40cm x 奥行 4cm"),
            (None, "30cm"),
        ):
            self.assertEqual(self._run(dims, feature).score, 1.0, (dims, feature))


if __name__ == "__main__":
    unittest.main()
