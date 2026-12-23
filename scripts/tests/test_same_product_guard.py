"""same_product_guard (navi-brain#211 R0) と article_pick への配線のテスト。"""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import article_pick  # noqa: E402
import same_product_guard as g  # noqa: E402


def _write(tmp_path, asin, title, jan=None, article=True):
    pa = tmp_path / "per_asin" / asin
    pa.mkdir(parents=True)
    item = {"asin": asin, "title": title}
    if jan:
        item["jan_code"] = jan
    (pa / "amazon.json").write_text(json.dumps({"asin": asin, "item": item}, ensure_ascii=False),
                                    encoding="utf-8")
    if article:
        arts = tmp_path / "articles"
        arts.mkdir(exist_ok=True)
        (arts / f"2026-12-01-{asin}.json").write_text(
            json.dumps({"product": {"asin": asin, "name_full": title}}, ensure_ascii=False),
            encoding="utf-8")


def _checker(tmp_path, items=()):
    idx = g.build_index(str(tmp_path / "articles"), str(tmp_path / "per_asin"))
    return g.make_checker(idx, items, per_asin_dir=str(tmp_path / "per_asin"))


def test_same_jan_is_same_product(tmp_path):
    _write(tmp_path, "B0AAAAAAA1", "たまごっちパラダイス ホワイト", jan="4582770015775")
    _write(tmp_path, "B0AAAAAAA2", "Tamagotchi Paradise White 別の出品", jan="4582770015775",
           article=False)
    assert _checker(tmp_path)("B0AAAAAAA2") == "B0AAAAAAA1"


def test_same_normalized_title_is_same_product(tmp_path):
    _write(tmp_path, "B0AAAAAAA1", "ナーフ レベルオプス ドゥームキャノン")
    _write(tmp_path, "B0AAAAAAA2", "ナーフ・レベルオプス (ドゥームキャノン)", article=False)
    assert _checker(tmp_path)("B0AAAAAAA2") == "B0AAAAAAA1"


def test_model_variants_are_not_same_product(tmp_path):
    # 型違い・部分一致は別の商品 (記事を分けて L3 の早見表でつなぐ)
    _write(tmp_path, "B0AAAAAAA1", "まわして変身！シャインアルカナロッド", jan="4582769902390")
    _write(tmp_path, "B0AAAAAAA2", "ミニチュアコレクション シャインアルカナロッド", jan="4582769900000",
           article=False)
    _write(tmp_path, "B0AAAAAAA3", "ジェリーブロックス ベーシック 20ピース", jan="4573205126975")
    _write(tmp_path, "B0AAAAAAA4", "ジェリーブロックス のりものセット 35ピース", jan="4573205126999",
           article=False)
    check = _checker(tmp_path)
    assert check("B0AAAAAAA2") is None
    assert check("B0AAAAAAA4") is None


def test_own_article_is_not_counted(tmp_path):
    _write(tmp_path, "B0AAAAAAA1", "ナーフ レベルオプス ドゥームキャノン", jan="4582770015775")
    assert _checker(tmp_path)("B0AAAAAAA1") is None


def test_short_title_and_missing_data_are_not_judged(tmp_path):
    _write(tmp_path, "B0AAAAAAA1", "パズル")
    _write(tmp_path, "B0AAAAAAA2", "パズル", article=False)
    check = _checker(tmp_path)
    assert check("B0AAAAAAA2") is None
    assert check("B0NODATA00") is None


def test_amazon_json_item_overrides_per_asin(tmp_path):
    _write(tmp_path, "B0AAAAAAA1", "ナーフ レベルオプス ドゥームキャノン", jan="4582770015775")
    items = [{"asin": "B0AAAAAAA9", "title": "x", "jan_code": "4582770015775"}]
    assert _checker(tmp_path, items)("B0AAAAAAA9") == "B0AAAAAAA1"


def test_select_candidates_drops_same_product_but_not_rewrites(capsys):
    hits = {"B0KW000002": "B0OLD00001", "B0RK000002": "B0OLD00002",
            "B0FP000002": "B0OLD00003", "B0RW000001": "B0OLD00004"}
    items = [{"asin": "B0KW000001"}, {"asin": "B0KW000002"}]
    out = article_pick.select_candidates(
        items, set(), ["B0RK000001", "B0RK000002"], ["B0FP000001", "B0FP000002"],
        ["B0RW000001"], seed=1, same_product=hits.get,
        character_terms_path="no-such-file.yaml", recent_character_counts={},
        cluster_plan_path="no-such-plan.yaml")
    asins = [r["asin"] if isinstance(r, dict) else r for r in out]
    assert "B0KW000002" not in asins
    assert "B0RK000002" not in asins
    assert "B0FP000002" not in asins
    assert "B0RW000001" in asins  # 書き直しは既存記事そのものなので外さない
    assert {"B0KW000001", "B0RK000001", "B0FP000001"} <= set(asins)
    assert "same product as an existing article" in capsys.readouterr().out


def test_select_candidates_fails_open_when_checker_raises():
    def boom(_a):
        raise RuntimeError("x")
    out = article_pick.select_candidates(
        [{"asin": "B0KW000001"}], set(), [], [], None, seed=1, same_product=boom,
        character_terms_path="no-such-file.yaml", recent_character_counts={},
        cluster_plan_path="no-such-plan.yaml")
    asins = [r["asin"] if isinstance(r, dict) else r for r in out]
    assert asins == ["B0KW000001"]


def test_sidecar_files_are_not_articles(tmp_path):
    _write(tmp_path, "B0AAAAAAA2", "ナーフ レベルオプス ドゥームキャノン", article=False)
    arts = tmp_path / "articles"
    arts.mkdir()
    # 本文の無い補助ファイルだけ残っている商品は、既存記事として数えない
    (arts / "2026-12-01-B0AAAAAAA1.seo.json").write_text("{}", encoding="utf-8")
    pa = tmp_path / "per_asin" / "B0AAAAAAA1"
    pa.mkdir(parents=True)
    (pa / "amazon.json").write_text(json.dumps(
        {"item": {"title": "ナーフ レベルオプス ドゥームキャノン"}}, ensure_ascii=False), encoding="utf-8")
    assert _checker(tmp_path)("B0AAAAAAA2") is None


def test_name_full_fallback_when_per_asin_missing(tmp_path):
    arts = tmp_path / "articles"
    arts.mkdir()
    (arts / "2026-12-01-B0AAAAAAA1.json").write_text(json.dumps(
        {"product": {"name_full": "ナーフ レベルオプス ドゥームキャノン"}}, ensure_ascii=False),
        encoding="utf-8")
    _write(tmp_path, "B0AAAAAAA2", "ナーフ レベルオプス ドゥームキャノン", article=False)
    assert _checker(tmp_path)("B0AAAAAAA2") == "B0AAAAAAA1"


def test_upc_12_digits_is_used(tmp_path):
    _write(tmp_path, "B0AAAAAAA1", "Imported toy A long name", jan="012345678905")
    _write(tmp_path, "B0AAAAAAA2", "Imported toy B other name", jan="012345678905", article=False)
    assert _checker(tmp_path)("B0AAAAAAA2") == "B0AAAAAAA1"


def test_claim_blocks_second_listing_in_same_run(tmp_path):
    (tmp_path / "articles").mkdir()
    _write(tmp_path, "B0AAAAAAA1", "新商品 ロングすべり台 3段ジム", jan="4580000000001", article=False)
    _write(tmp_path, "B0AAAAAAA2", "新商品 ロングすべり台 3段ジム 別出品", jan="4580000000001",
           article=False)
    check = _checker(tmp_path)
    out = article_pick.select_candidates(
        [{"asin": "B0AAAAAAA1"}, {"asin": "B0AAAAAAA2"}], set(), [], [], None, seed=1,
        same_product=check, character_terms_path="no-such-file.yaml",
        recent_character_counts={}, cluster_plan_path="no-such-plan.yaml")
    asins = [r["asin"] if isinstance(r, dict) else r for r in out]
    assert len(asins) == 1


def test_sourced_backlog_uses_same_product(tmp_path, monkeypatch):
    import sourced_backlog
    per = tmp_path / "per"
    for a in ("B0AAAAAAA1", "B0AAAAAAA2"):
        (per / a).mkdir(parents=True)
    monkeypatch.setattr(sourced_backlog, "third_party_sites", lambda d, a: {"x", "y", "z"})
    monkeypatch.setattr(sourced_backlog, "_fetched_at", lambda d, a: "2026-12-01")
    out = sourced_backlog.candidates(set(), 5, per_dir=str(per),
                                     same_product={"B0AAAAAAA2": "B0OLD00001"}.get)
    assert out == ["B0AAAAAAA1"]


# ---------------------------------------------------------------- 色違い (Decision, K 2026-12-10)

class _FakeResp:
    def __init__(self, status, p=None):
        self.status_code = status
        self._p = p

    def json(self):
        return {"answers": {"same_product": {"noul": self._p, "confidence": 0.9}}}


def _decision_checker(tmp_path, answer, calls=None, items=()):
    def decider(a, b):
        if calls is not None:
            calls.append((a, b))
        return answer(a, b)
    idx = g.build_index(str(tmp_path / "articles"), str(tmp_path / "per_asin"))
    return g.make_checker(idx, items, per_asin_dir=str(tmp_path / "per_asin"), decider=decider)


def test_colour_variant_is_same_product_when_decider_says_so(tmp_path):
    _write(tmp_path, "B0AAAAAAA1", "ボーネルンド ボリー しわくちゃボール 150mm 黄 3歳頃 VO1500-Y")
    _write(tmp_path, "B0AAAAAAA2", "ボーネルンド ボリー しわくちゃボール 150mm 赤 3歳頃 VO1500-R",
           article=False)
    calls = []
    check = _decision_checker(tmp_path, lambda a, b: True, calls)
    assert check("B0AAAAAAA2") == "B0AAAAAAA1"
    assert len(calls) == 1


def test_decider_false_keeps_candidate(tmp_path):
    _write(tmp_path, "B0AAAAAAA1", "MAGBLOCK 30ピース マグネットブロック 磁石ブロック 知育玩具")
    _write(tmp_path, "B0AAAAAAA2", "MAGBLOCK 70ピース マグネットブロック 磁石ブロック 知育玩具",
           article=False)
    assert _decision_checker(tmp_path, lambda a, b: False)("B0AAAAAAA2") is None


def test_dissimilar_titles_are_not_asked(tmp_path):
    _write(tmp_path, "B0AAAAAAA1", "レゴ シティ 除雪車 60490")
    _write(tmp_path, "B0AAAAAAA2", "くもん出版 NEWたんぐらむ 知育玩具", article=False)
    calls = []
    assert _decision_checker(tmp_path, lambda a, b: True, calls)("B0AAAAAAA2") is None
    assert calls == []


def test_jan_match_does_not_ask_decider(tmp_path):
    _write(tmp_path, "B0AAAAAAA1", "たまごっちパラダイス ホワイト", jan="4582770015775")
    _write(tmp_path, "B0AAAAAAA2", "たまごっちパラダイス ホワイト 別", jan="4582770015775", article=False)
    calls = []
    assert _decision_checker(tmp_path, lambda a, b: True, calls)("B0AAAAAAA2") == "B0AAAAAAA1"
    assert calls == []


def test_decider_compares_with_claimed_candidate(tmp_path):
    (tmp_path / "articles").mkdir()
    _write(tmp_path, "B0AAAAAAA1", "シャオール 鈴付き わっかミラー さくら 割れない鏡 知育玩具", article=False)
    _write(tmp_path, "B0AAAAAAA2", "シャオール 鈴付き わっかミラー ひまわり 割れない鏡 知育玩具", article=False)
    check = _decision_checker(tmp_path, lambda a, b: True)
    assert check("B0AAAAAAA1") is None
    check.claim("B0AAAAAAA1")
    assert check("B0AAAAAAA2") == "B0AAAAAAA1"


def test_decider_error_fails_open(tmp_path):
    _write(tmp_path, "B0AAAAAAA1", "ボーネルンド ボリー しわくちゃボール 150mm 黄")
    _write(tmp_path, "B0AAAAAAA2", "ボーネルンド ボリー しわくちゃボール 150mm 赤", article=False)

    def boom(a, b):
        raise RuntimeError("x")
    assert _decision_checker(tmp_path, boom)("B0AAAAAAA2") is None


def test_decision_decider_threshold_cache_and_disable(tmp_path):
    cache = tmp_path / "c.json"
    posts = []

    def post(url, json=None, headers=None, timeout=None):
        posts.append(json)
        return _FakeResp(200, 0.7 if "赤" in json["input"] else 0.3)
    d = g.DecisionDecider("k", str(cache), post=post)
    assert d("ボリー 黄", "ボリー 赤") is True
    assert d("ボリー 赤", "ボリー 黄") is True  # 順番を入れ替えても同じ組 (聞き直さない)
    assert d("ボリー 黄", "ボリー 青") is False
    assert len(posts) == 2 and d.same == 2
    d2 = g.DecisionDecider("k", str(cache), post=lambda *a, **k: _FakeResp(500))
    assert d2("ボリー 黄", "ボリー 赤") is True  # ファイルに覚えた答え
    assert d2("ボリー 黄", "ボリー 緑") is None and d2.disabled
    assert d2("ボリー 黄", "ボリー 紫") is None and d2.calls == 1  # 失敗後は聞かない


def test_decision_decider_max_calls(tmp_path):
    d = g.DecisionDecider("k", None, post=lambda *a, **k: _FakeResp(200, 0.9), max_calls=1)
    assert d("a", "b") is True
    assert d("a", "c") is None


def test_decider_from_env(tmp_path):
    assert g.decider_from_env({}) is None
    kf = tmp_path / "k.env"
    kf.write_text("OTHER=1\nGEMINI_API_KEY='abc'\n", encoding="utf-8")
    d = g.decider_from_env({"SAME_PRODUCT_DECISION_KEY_FILE": str(kf),
                            "SAME_PRODUCT_DECISION_CACHE": str(tmp_path / "c.json")})
    assert d.key == "abc" and d.cache_path == str(tmp_path / "c.json")
    assert g.decider_from_env({"GEMINI_API_KEY": "z"}).key == "z"
    assert g.decider_from_env({"SAME_PRODUCT_DECISION_KEY_FILE": str(tmp_path / "none")}) is None


def test_decision_decider_rejects_out_of_range_probability():
    d = g.DecisionDecider("k", None, post=lambda *a, **k: _FakeResp(200, 1.5))
    assert d("a", "b") is None and d.disabled


def test_same_model_number_is_asked_even_when_titles_differ(tmp_path):
    """似かたが下限に届かない色違い (2026-12-22 に 2 本とも記事になった組) を聞く。"""
    _write(tmp_path, "B0AAAAAAA1", "ソニック なわとび クイックスピンクロス バイオレット QX-5078-V")
    _write(tmp_path, "B0AAAAAAA2", "ソニック(Sonic) なわとび クイックスピンクロス ライトブルー QX-5078-LB",
           article=False)
    _write(tmp_path, "B0AAAAAAA3", "クツワ STAD スポーツなわとび NT010 ブルー 長さ2.7m")
    _write(tmp_path, "B0AAAAAAA4", "クツワ なわとび スポーツなわとび パープル NT010PU", article=False)
    calls = []
    check = _decision_checker(tmp_path, lambda a, b: True, calls)
    assert check("B0AAAAAAA2") == "B0AAAAAAA1"
    assert check("B0AAAAAAA4") == "B0AAAAAAA3"
    assert len(calls) == 2


def test_model_stems():
    assert g.model_stems("なわとび QX-5078-LB") == g.model_stems("なわとび ＱＸ－5078－Ｖ") == {"QX5078"}
    assert g.model_stems("NT010PU") == {"NT010"}
    # 寸法・車両の形式・年は型番とみなさない
    assert g.model_stems("プラレール E233系 W310×H220×D265mm 2026 20ピース") == frozenset()
    assert g.model_stems(None) == frozenset()
