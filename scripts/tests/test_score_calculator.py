"""知育スコア (navi-brain#293): 事実 → 4 つの軸 → 点。決まりが全部の組み合わせで崩れないこと。"""
from __future__ import annotations

import itertools
import json
import pathlib
import re
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import maker_evidence  # noqa: E402
import play_facts  # noqa: E402
import score_calculator as sc  # noqa: E402
from brand_normalizer import NormalizedBrand  # noqa: E402

FLAGS = ("proven", "split", "vary", "step", "end", "part")


def _all():
    for level, edu in itertools.product((1, 2, 3), range(5)):
        for on in itertools.product((0, 1), repeat=len(FLAGS)):
            yield {"maker_level": level, "edu": edu, **dict(zip(FLAGS, on))}


ALL = list(_all())


def _result(bd):
    t = sc.total(bd)
    return sc.ScoreResult(total_100=t, ivs_score=round(t / 20, 2), breakdown=bd,
                          labels={"edu": ["組み立て・数", "ことば", "想像", "手と体"][:bd["edu"]],
                                  "awards": ["グッド・トイ2021"], "unit": "部品" if bd["part"] else "本体"})


def test_axes_are_1_to_5_and_total_stays_in_range():
    for bd in ALL:
        assert set(sc.compute_ivs_axes(bd)) == {k for k, _, _ in sc.AXES}
        assert all(v in (1, 2, 3, 4, 5) for v in sc.compute_ivs_axes(bd).values())
        low, top = sc.score_range(bd)
        assert 50 <= low <= sc.total(bd) <= top <= 96      # 100 点は付けない (K 2026-12-28)
    assert max(sc.total(bd) for bd in ALL) == 96 and sc.TRUSTED_MIN == 68


def test_cutoff_means_verified_maker_and_whole_toy():
    """一覧に載せる 68 点 (ivs 3.4) は、作り手を確かめられた本体とぴったり同じ集まり。"""
    for bd in ALL:
        t = sc.total(bd)
        whole = bd["maker_level"] == 3 and not bd["part"]
        assert (t >= sc.TRUSTED_MIN) == whole == sc.is_trusted(bd)
        assert (round(t / 20, 2) >= sc.TRUSTED_MIN_IVS) == whole


def test_unknown_maker_never_beats_company_or_verified():
    for a, b in ((1, 2), (2, 3)):
        top = max(sc.total(bd) for bd in ALL if bd["maker_level"] == a)
        bottom = min(sc.total(bd) for bd in ALL if bd["maker_level"] == b and not bd["part"])
        assert top < bottom
    assert max(sc.total(bd) for bd in ALL if bd["maker_level"] == 1) == sc.UNVERIFIED_MAX


def test_one_more_good_fact_never_lowers_the_score():
    for bd in ALL:
        t = sc.total(bd)
        for k in ("proven", "split", "vary", "step"):
            if not bd[k]:
                assert sc.total({**bd, k: 1}) >= t, (bd, k)
        if bd["edu"] < 4:
            assert sc.total({**bd, "edu": bd["edu"] + 1}) >= t
        if not bd["part"]:
            assert sc.total({**bd, "part": 1}) <= t      # 部品は本体より上に出ない


def test_breakdown_adds_up_to_the_score():
    """「点の内訳」の帯: 基本点 + 足した点 = 総合点、総合点 + 残り = 上端。"""
    for bd in ALL:
        x = sc.explain(_result(bd))
        t = sc.total(bd)
        assert x["base"] + sum(p for _, _, p in x["plus"]) == t, bd
        assert t + x["rest"] == x["top"], bd
        assert all(p > 0 for _, _, p in x["plus"])
        if x["rest"] and x["trusted"]:
            assert x["more"], bd      # 残りの点があるなら、何が増えれば足すのかを言える
        assert bool(x["cap"]) == (not x["trusted"])
        assert "基本点" in x["base_word"], bd


def test_a_proven_company_changes_the_axis_but_not_the_score():
    """実績の厚い会社は軸が 5 になるだけ。大手というだけで点は上がらない。確かめられない品では何も起きない。"""
    for bd in ALL:
        plain, proven = {**bd, "proven": 0}, {**bd, "proven": 1}
        assert sc.total(plain) == sc.total(proven)
        a, b = sc.compute_ivs_axes(plain), sc.compute_ivs_axes(proven)
        assert b["maker"] - a["maker"] == (1 if bd["maker_level"] == 3 else 0)
        assert {k: v for k, v in a.items() if k != "maker"} == {k: v for k, v in b.items() if k != "maker"}


def test_an_award_is_a_badge_not_a_point():
    for bd in ALL:
        x = sc.explain(_result(bd))
        assert not any("受賞" in w for w in [*x["more"], *(w for _, w, _ in x["plus"])])


def test_low_reason_only_below_usual():
    for bd in ALL:
        r = _result(bd)
        if sc.is_trusted(bd):
            assert sc.low_reason(r, 0) == ""
            if r.total_100 < 84:
                assert sc.low_reason(r, 84).endswith("ため")
        else:
            assert sc.low_reason(r, 0)      # 上限が付く品には、必ず理由が付く


def _repo(tmp_path, asin, facts=None, item=None, evidence=None):
    d = tmp_path / "data" / "raw" / "per_asin" / asin
    d.mkdir(parents=True)
    (d / "amazon.json").write_text(json.dumps({"item": item or {}}), encoding="utf-8")
    (tmp_path / "data" / "maker_evidence.json").write_text(json.dumps(evidence or {}), encoding="utf-8")
    if facts:
        play_facts.save(asin, facts, tmp_path)
    return tmp_path


def _brand(tier):
    return NormalizedBrand(canonical="x", tier=tier, region="JP")


def test_calculate_from_files(tmp_path):
    asin = "B0TEST0001"
    root = _repo(tmp_path, asin, {"v": 1, "src": "s", "kind": "game",
                                  "play": {"split": 0, "vary": 1, "step": 1, "end": 0}})
    art = {"product": {"asin": asin, "name": "ゲーム", "edu_domains": ["math", "math", "unknown"]}}
    r = sc.calculate(art, _brand("A"), repo_root=root)
    known = [d for d in ["math"] if d in sc.EDU_LABELS]
    assert r.breakdown["edu"] == len(known) and r.labels["kind"] == "game"
    assert r.breakdown["vary"] == r.breakdown["step"] == 1
    assert r.total_100 == sc.total(r.breakdown) and r.ivs_score == round(r.total_100 / 20, 2)
    assert sc.calculate(art, _brand("D"), repo_root=root).total_100 <= sc.UNVERIFIED_MAX


def test_the_award_ledger_reaches_the_badge_but_not_the_score(tmp_path):
    asin, art = "B0TEST0009", {"product": {"asin": "B0TEST0009", "name": "積み木", "brand": "よい会社"}}
    ledger = {"makers": {"よい会社": {"company": "株式会社よい会社", "level": 3}}}
    before = sc.calculate(art, _brand("D"), repo_root=_repo(tmp_path / "a", asin, evidence=ledger))
    after = sc.calculate(art, _brand("D"), repo_root=_repo(tmp_path / "b", asin, evidence={
        **ledger, "goodtoy": {asin: 2021}, "records": {"よい会社": ["goodtoy"]}}))
    assert (before.total_100, before.breakdown) == (after.total_100, after.breakdown)
    assert before.labels["awards"] == [] and after.labels["awards"] == ["グッド・トイ2021"]
    big = sc.calculate(art, _brand("D"), repo_root=_repo(tmp_path / "c", asin, evidence={
        **ledger, "records": {"よい会社": ["member", "store"]}}))
    assert big.breakdown["proven"] == 1 and big.total_100 == before.total_100


def test_part_and_single_use_come_from_the_name_every_time(tmp_path):
    """名前の決まりは保存しない。決まりを直せば、読み直さなくても点に入る。"""
    asin = "B0TEST0003"
    root = _repo(tmp_path, asin, {"v": 1, "src": "s", "kind": "toy", "unit": "本体", "single_use": False,
                                  "play": {"split": 0, "vary": 0, "step": 0, "end": 0}})
    r = sc.calculate({"product": {"asin": asin, "name": "追加パーツ シールブック"}}, _brand("A"), repo_root=root)
    assert r.breakdown["part"] == 1 and r.breakdown["end"] == 1


def test_calculate_without_facts_uses_only_the_name(tmp_path):
    """記事の PR より先に事実を読めなかった日も、点は出る (書かれていないのと同じ扱い)。"""
    asin = "B0TEST0002"
    root = _repo(tmp_path, asin)
    r = sc.calculate({"product": {"asin": asin, "name": "追加レール 直線レールセット"}}, _brand("A"), repo_root=root)
    assert r.breakdown["part"] == 1 and not any(r.breakdown[k] for k in ("split", "vary", "step"))


def test_price_reviews_and_media_do_not_move_the_score(tmp_path):
    asin = "B0TEST0003"
    root = _repo(tmp_path, asin)
    base = {"product": {"asin": asin, "name": "積み木"}}
    rich = {"product": {**base["product"], "best_price": 100, "prices": {"amazon": {"price": 100}},
                        "certifications": ["STマーク"], "review_summary": "最高"},
            "youtube_embeds": [1, 2], "news": [1], "books": [1]}
    assert sc.calculate(base, _brand("B"), repo_root=root).total_100 == \
        sc.calculate(rich, _brand("B"), repo_root=root).total_100


@pytest.mark.parametrize("path", ["hugo/layouts/partials/score_minichart.html", "hugo/assets/js/utils/product-card.js"])
def test_axis_names_match_everywhere(path):
    """軸の名前・キーの正本は score_calculator.AXES。一覧のカードと比較表が同じ名前を使っていること。"""
    text = (ROOT / path).read_text(encoding="utf-8")
    for key, icon, label in sc.AXES:
        assert f'"{label}"' in text and icon in text, label
        assert re.search(rf"\b(axes|ax)\.{key}\b", text), key
    assert not re.search(r"\b(axes|ax)\.(education|safety|cost_performance)\b", text)


@pytest.mark.parametrize("path", ["hugo/layouts/partials/score_minichart.html", "hugo/assets/js/utils/product-card.js"])
def test_axis_name_and_bar_never_share_a_line(path):
    """名前 → 点 → バーの順に並べ、バーは CSS で 1 段を使い切る。名前が長くなってもバーに重ならない。"""
    text = (ROOT / path).read_text(encoding="utf-8")
    at = [text.index(f'class="score-minichart-{c}"') for c in ("label", "value", "bar")]
    assert at == sorted(at)
    css = (ROOT / "hugo/assets/css/extended/custom.css").read_text(encoding="utf-8")
    bar = re.search(r"^\.score-minichart-bar \{(.*?)\}", css, re.S | re.M).group(1)
    assert "grid-column: 1 / -1" in bar


def test_axis_names_in_the_reader_page():
    text = (ROOT / "hugo/content/about-score.md").read_text(encoding="utf-8")
    for _, icon, label in sc.AXES:
        assert f"{icon} {label}" in text
    for n in (sc.TRUSTED_MIN, sc.UNVERIFIED_MAX):
        assert str(n) in text
    assert f"{sc.TRUSTED_MIN}〜{sc._TOP[3]} 点" in text and "〜100 点" not in text
    assert f"{maker_evidence.GOODTOY}を {maker_evidence.GOODTOY_WINS} 回以上" in text
    assert f"{maker_evidence.PROVEN_RECORDS} つ以上" in text


def test_quiz_uses_existing_axes():
    text = (ROOT / "hugo/assets/js/diagnosis_core.js").read_text(encoding="utf-8")
    used = set(re.findall(r'axis: "(\w+)"', text))
    assert used and used <= {k for k, _, _ in sc.AXES}


def test_committed_evidence_is_readable():
    ev = maker_evidence.load(ROOT)
    assert ev["jan_prefixes"] and ev["makers"] and ev["awards"] and ev["store_listed"]
    assert ev["goodtoy"] and ev["records"]
    assert {e["level"] for e in ev["makers"].values()} <= {1, 2, 3}
