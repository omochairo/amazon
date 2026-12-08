"""narrative_monotony.py (navi-brain#165 R2) のテスト。"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import narrative_monotony as nm  # noqa: E402


def _article(narrative, date="2026-12-01T10:00:00+09:00"):
    return {"date": date, "title": "テスト積み木", "product": {"name": "テスト積み木", "brand": "テスト社"},
            "narrative": narrative}


V7 = {
    "why_this_product": ["「なぜ選ばれるのか」が気になる方も多いはずです。", "選ばれている理由は木の手触りです。",
                         "公式ページでは国産ブナ材の無塗装仕上げと書かれています。", "長く使いたい家庭に向く一品です。"],
    "daily_use": ["実際の遊びでは積んで崩す遊びが中心です。", "国産ブナ材の無塗装仕上げなので手触りがやさしい作りです。"],
    "safety_note": ["国産ブナ材の無塗装仕上げで角が丸く削られています。", "小さな子でも安心です。"],
    "gift_appeal": ["贈り物としての強みは見た目です。", "執筆時点でAmazon価格は3,980円です。"],
    "closing": ["総合的に、積み木を初めて買う家庭に向いています。", "ぜひ検討してみてください。"],
}

V8 = {
    "why_this_product": ["決め手は国産ブナ材の重さで、積んだときに崩れにくいことです。",
                         "公式ページに材の説明があります。重さがあるぶん、1歳台の子でも高く積めます。"],
    "daily_use": ["1歳台は積んで崩す遊びが中心です。", "購入者の声では、2歳ごろから家や道を作る遊びに変わったそうです。"],
    "safety_note": ["角は丸く削られていますが、重さがあるので投げる時期は目を離さないでください。",
                    "塗装はしていません。"],
    "gift_appeal": ["自宅用向きです。箱が簡素で、贈り物の見栄えはしません。", "贈るなら包装を別に用意してください。"],
    "closing": ["積み木を長く使いたい家庭には本品が合います。", "軽いものを好む子や、色で遊びたい子には別の商品をおすすめします。"],
}


def test_split_sentences():
    assert nm.split_sentences("一文目です。二文目です！「三」です。") == ["一文目です。", "二文目です！", "「三」です。"]
    assert nm.split_sentences("") == []


def test_v7_shape_is_flagged():
    m = nm.article_metrics(_article(V7))
    assert m["sections"]["why_this_product"]["one_sentence_paras"] == 4
    assert m["sections"]["gift_appeal"]["price_stock"] is True
    assert m["closing_recommends"] is True
    assert m["closing_has_not_for"] is False
    # 「国産ブナ材」が 3 セクションに出るので重複が数えられる
    assert m["dup_sentences"] >= 2


def test_v8_shape_is_not_flagged():
    m = nm.article_metrics(_article(V8))
    assert m["sections"]["why_this_product"]["one_sentence_paras"] == 1  # 1 要素目の言い切りだけ
    assert not any(s["price_stock"] for s in m["sections"].values())
    assert m["closing_recommends"] is False
    assert m["closing_has_not_for"] is True


def test_string_narrative_and_missing():
    m = nm.article_metrics(_article({"why_this_product": "一文目です。二文目です。"}))
    assert m["sections"]["why_this_product"]["paras"] == 1
    assert nm.article_metrics({"narrative": None}) is None
    assert nm.article_metrics(_article({})) is None


def test_run_groups_by_date_and_latest_per_asin(tmp_path):
    (tmp_path / "2026-10-01-B000000001.json").write_text(
        json.dumps(_article(V7, "2026-10-01T10:00:00+09:00"), ensure_ascii=False), encoding="utf-8")
    # 同じ ASIN の新しいファイルだけ数える
    (tmp_path / "2026-12-05-B000000001.json").write_text(
        json.dumps(_article(V8, "2026-12-05T10:00:00+09:00"), ensure_ascii=False), encoding="utf-8")
    (tmp_path / "2026-10-02-B000000002.json").write_text(
        json.dumps(_article(V7, "2026-10-02T10:00:00+09:00"), ensure_ascii=False), encoding="utf-8")
    (tmp_path / "not-an-article.json").write_text("{}", encoding="utf-8")
    res = nm.run(tmp_path, ["2026-12-01"])
    assert res["<2026-12-01"]["articles"] == 1
    assert res[">=2026-12-01"]["articles"] == 1
    assert res[">=2026-12-01"]["narrative_price_stock_rate"] == 0
    assert res["<2026-12-01"]["narrative_price_stock_rate"] == 1


def test_three_way_split_labels(tmp_path):
    for i, d in enumerate(["2026-08-01", "2026-10-01", "2026-12-05"]):
        (tmp_path / f"{d}-B00000000{i}.json").write_text(
            json.dumps(_article(V7, d), ensure_ascii=False), encoding="utf-8")
    res = nm.run(tmp_path, ["2026-09-01", "2026-11-15"])
    assert set(res) == {"<2026-09-01", "2026-09-01..2026-11-15", ">=2026-11-15"}
