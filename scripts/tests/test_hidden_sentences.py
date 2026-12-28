"""一覧にある注意文だけを、ページに出さない (navi-brain#287 D)。"""
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import hidden_sentences as hs  # noqa: E402

WARN = "対象年齢を守って遊ばせてください。"
FACT = "引っ張る力が強いと倒れます。"


def _data(**kw):
    d = {"narrative": {"safety_note": [FACT + WARN], "closing": WARN},
         "faq": [{"question": "何歳から？", "answer": "3歳からです。" + WARN}],
         "persona_fit": {"not_recommended_for": [WARN, "音が気になる方"]},
         "product": {"cons": [WARN, "音が大きい"]}}
    d.update(kw)
    return d


def test_only_listed_sentences_go():
    d = _data()
    assert hs.apply(d, {WARN: ""}) == 4
    assert d["narrative"] == {"safety_note": [FACT], "closing": WARN}  # ほかの節は触らない
    assert d["faq"][0]["answer"] == "3歳からです。"
    assert d["persona_fit"]["not_recommended_for"] == ["音が気になる方"]
    assert d["product"]["cons"] == ["音が大きい"]


def test_not_listed_article_is_untouched():
    d = _data()
    assert hs.apply(d, None) == 0
    assert d == _data()


def test_tail_of_a_longer_sentence_is_not_cut():
    long = "磁石が入っているので、" + WARN
    d = _data(narrative={"safety_note": long})
    hs.apply(d, {WARN: ""})
    assert d["narrative"]["safety_note"] == long


def test_list_item_does_not_cut_the_head_of_a_sentence():
    item = "3歳未満は誤飲リスクあり"
    d = _data(narrative={"safety_note": item + "、磁石が外れると危険です。"}, product={"cons": [item, "音が大きい"]})
    hs.apply(d, {item: ""})
    assert d["narrative"]["safety_note"] == item + "、磁石が外れると危険です。"
    assert d["product"]["cons"] == ["音が大きい"]


def test_orphan_connector_is_dropped_only_at_the_new_head():
    for note, want in ((WARN + "一方で、" + FACT, FACT), ([WARN, "ただし、" + FACT], [FACT]),
                       ([FACT, WARN, "ただし、" + FACT], [FACT, "ただし、" + FACT])):
        d = _data(narrative={"safety_note": note})
        hs.apply(d, {WARN: ""})
        assert d["narrative"]["safety_note"] == want


def test_no_empty_boxes():
    d = _data(narrative={"safety_note": [WARN]}, faq=[{"question": "何歳から？", "answer": WARN}],
              product={"cons": [WARN]})
    hs.apply(d, {WARN: ""})
    assert d["narrative"]["safety_note"] == []  # 節ごと出ない
    assert d["faq"][0]["answer"] == WARN
    assert d["product"]["cons"] == [WARN]


def test_mixed_sentence_is_replaced_everywhere():
    mixed, fact = "小さいので誤飲に注意が必要です。", "小さめです。"
    d = _data(narrative={"safety_note": [mixed + FACT]}, faq=[{"question": "大きさは？", "answer": mixed}],
              persona_fit={"not_recommended_for": [mixed]}, product={"cons": [mixed]})
    assert hs.apply(d, {mixed: fact}) == 4
    assert d["narrative"]["safety_note"] == [fact + FACT]
    assert d["faq"][0]["answer"] == fact
    assert d["persona_fit"]["not_recommended_for"] == d["product"]["cons"] == [fact]


def test_list_file():
    raw = json.loads((ROOT / hs.DEFAULT_PATH).read_text(encoding="utf-8"))
    assert raw["items"]
    for asin, sentences in raw["items"].items():
        assert len(asin) == 10 and asin == asin.upper() and sentences, asin
        for old, new in sentences.items():
            assert old and old == old.strip() and new == new.strip() and old != new, asin
            assert not new or old.endswith("。") == new.endswith("。"), asin
            # 差し替えた文が別の行にもう一度かからない (同じ FAQ は faq と faq_merged の両方から通る)
            assert hs._rewrite(new, sentences) == new and new not in sentences, asin
