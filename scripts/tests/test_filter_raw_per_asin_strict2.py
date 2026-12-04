"""filter_raw_per_asin.filter_items の strict=2 (youtube/news の商品同定判定)。

裏付け語なし ASIN 経路 (2026-09-24) の真陽性と、§4.7 (2026-07-07) で strict=2 を
入れた理由である「同ブランド/同ライン別商品」の陰性を並べて固定する。
タイトルはいずれも本番の per_asin raw / ターゲットから採った実物。
"""

import json
import sys
from collections import defaultdict
from pathlib import Path
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import filter_raw_per_asin as frpa  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _passes(target: str, video: str, shared: set | None = None,
            with_title: bool = True) -> bool:
    # allows_title_only_path (#8162 案B/C) は ASIN の raw プール全体で判定する
    # ゲートで、ここでの目的 (bounded な断片一致そのものの単体テスト) とは
    # 別の関心事なので常に通す。ゲート自体のテストは fixture を使う下のブロック。
    brands, series = frpa.extract_brand_series(target)
    model = frpa.extract_model_number(target)
    tokens = frpa.tokenize(target)
    terms = frpa.extract_product_terms(target, brands, series)
    with mock.patch.object(frpa, "allows_title_only_path", return_value=True):
        return bool(frpa.filter_items(
            [{"title": video, "url": "u"}], brands, series, model, tokens, terms,
            ["title"], top_n=1, strict=2, shared_terms=shared or set(),
            asin_title=target if with_title else ""))


KNOWN_POSITIVES = [
    ("きらめく財宝", "おうちでボードゲーム#5『きらめく財宝』"),
    ("きらめく財宝", "最近ハマってる☺️きらめく財宝  #shorts"),
    # 12 字で切れた product_term (ミュウミュウおすわりぬい) は部分一致しない。
    # 文字種の断片を順に拾う経路で当たる。
    ("ミュウミュウおすわりぬいぐるみ",
     "BabyBusミュウミュウのふわふわおすわりぬいぐるみ"),
    ("クラッシュアイスゲーム", "皆知ってる『クラッシュアイスゲーム』今更やっても面白い説"),
    ("NEW OH!寿司ゲーム", "お寿司を積んで、はらはらドキドキバランスゲーム！「NEW OH！寿司ゲーム」"),
    ("金庫破りのジギ", "フクハナのボードゲーム紹介 No.123：金庫破りのジギ"),
    ("やみつきボックス+", "生後9ヶ月がやみつきボックス＋に夢中！✨知育玩具レビュー"),
]


@pytest.mark.parametrize("target,video", KNOWN_POSITIVES)
def test_brandless_target_passes_matching_video(target, video):
    assert _passes(target, video)


def test_without_asin_title_keeps_previous_behaviour():
    # asin_title を渡さない呼び出し (news / 既存の one-off) は従来どおり落とす
    assert not _passes("きらめく財宝", "おうちでボードゲーム#5『きらめく財宝』",
                       with_title=False)


KNOWN_NEGATIVES = [
    # §4.7 の実測 (2026-07-07): franchise + カテゴリの共有語だけで別商品が通った
    ("ナノブロック ポケットモンスター リザードン",
     "ナノブロック ポケットモンスター カビゴン 作ってみた",
     {"ナノブロック", "ポケットモンスター"}),
    ("アンパンマン あそびがいっぱいよくばりバケツ",
     "アンパンマン わくわくのりものブロックバケツで遊ぶ", set()),
    ("GraviTrax POWER スターターセット",
     "GraviTrax POWER エレベーター 紹介", {"GraviTrax", "POWER"}),
    # 裏付け語なし経路で塞ぐ同ライン別商品 (2026-09-24 の per_asin raw から)
    ("はじめてのブロック", "【PV】はじめてのブロックワゴン　ブロックラボ", set()),
    ("エヴァンゲリオンプライム2号機",
     "【シナジネクス】トランスフォーマー×エヴァンゲリオンコラボ　"
     "エヴァンゲリオンプライム初号機 商品紹介PV", set()),
    ("25音 カラフル鉄琴", "カラフル鉄琴 20音（半音付き） #おもちゃ #楽器", set()),
    ("ばいきんまんブロックバケツ",
     "BlockLabo ばいきんまんのくるくるメカ工場ブロックバケツ！ トイキッズ", set()),
    ("やみつきボックス", "トイローヤル たのしく知育! やみつきボックス+ ( 知育玩具 )",
     set()),
    ("LaQ ブルーインパルス", "ブルーインパルス 展示飛行 松島基地", set()),
    ("キッズドラムセット", "キッズドラムの発表会を成功させたい!!", set()),
]


@pytest.mark.parametrize("target,video,shared", KNOWN_NEGATIVES)
def test_same_line_other_product_stays_rejected(target, video, shared):
    assert not _passes(target, video, shared)
    assert not _passes(target, video, shared, with_title=False)


def test_target_with_corroborator_does_not_use_title_path():
    # 共有語 (GraviTrax) を持つ ASIN は従来経路のまま: 固有語 1 語だけでは足りない
    assert not _passes("GraviTrax 追加パーツ トランポリン",
                       "トランポリン 室内 子ども", {"GraviTrax", "追加パーツ"})


def _first(target: str, video: str, shared: set | None = None,
           with_title: bool = True, verified_urls: set | None = None) -> dict:
    brands, series = frpa.extract_brand_series(target)
    model = frpa.extract_model_number(target)
    tokens = frpa.tokenize(target)
    terms = frpa.extract_product_terms(target, brands, series)
    with mock.patch.object(frpa, "allows_title_only_path", return_value=True):
        result = frpa.filter_items(
            [{"title": video, "url": "u"}], brands, series, model, tokens, terms,
            ["title"], top_n=1, strict=2, shared_terms=shared or set(),
            asin_title=target if with_title else "", verified_urls=verified_urls)
    assert result, "expected a match"
    return result[0]


@pytest.mark.parametrize("target,video", KNOWN_POSITIVES)
def test_title_only_path_tags_the_item(target, video):
    # 裏付け語なし経路 (title_chunks) だけで strong になった項目は
    # _match: "title_only" を付ける (#8162 案 A)。
    assert _first(target, video).get("_match") == "title_only"


def test_strong_anchor_match_is_not_tagged():
    # brand/series/shared に裏付けられた既存 strong 経路は tag を付けない。
    item = _first("アンパンマン ことばずかんプラス",
                  "アンパンマンの ことばずかんプラス で遊んでみた")
    assert "_match" not in item


def test_exclude_title_only_drops_only_tagged_items():
    kept = {"title": "keep", "url": "u1"}
    dropped = {"title": "drop", "url": "u2", "_match": "title_only"}
    assert frpa.exclude_title_only([kept, dropped]) == [kept]
    assert frpa.exclude_title_only({"items": [kept, dropped]}) == {"items": [kept]}
    # dict/list 以外・items の無い dict は素通し
    assert frpa.exclude_title_only(None) is None
    assert frpa.exclude_title_only({"foo": "bar"}) == {"foo": "bar"}


# --------------------------------------------------------------------------
# 人が確認した title_only の解禁 (#8320): data/title_only_verified.json に
# ある ASIN x URL だけ title_only_verified にして、公開経路で除外しない。
# --------------------------------------------------------------------------

def test_verified_title_only_item_is_kept_for_publishing():
    target, video = KNOWN_POSITIVES[0]
    item = _first(target, video, verified_urls={"u"})
    assert item["_match"] == "title_only_verified"
    assert frpa.exclude_title_only([item]) == [item]
    # 別の URL が確認済みでも、この項目は従来どおり除外される
    other = _first(target, video, verified_urls={"u-other"})
    assert other["_match"] == "title_only"
    assert frpa.exclude_title_only([other]) == []


def test_verified_urls_do_not_create_matches():
    # 確認済みリストは title_only の昇格だけに使い、strong の根拠にはしない
    brands, series = frpa.extract_brand_series("GraviTrax 追加パーツ トランポリン")
    assert not frpa.filter_items(
        [{"title": "トランポリン 室内 子ども", "url": "u"}], brands, series, "",
        set(), {"トランポリン"}, ["title"], strict=2,
        shared_terms={"GraviTrax", "追加パーツ"},
        asin_title="GraviTrax 追加パーツ トランポリン", verified_urls={"u"})


def test_load_title_only_verified(tmp_path):
    assert frpa.load_title_only_verified(tmp_path / "missing.json") == {}
    (tmp_path / "broken.json").write_text("{", encoding="utf-8")
    assert frpa.load_title_only_verified(tmp_path / "broken.json") == {}
    p = tmp_path / "v.json"
    p.write_text(json.dumps({"verified": [
        {"asin": "A1", "url": "u1"}, {"asin": "A1", "url": "u2"},
        {"asin": "A2", "url": "u3"}, {"asin": "", "url": "u4"}, "junk"]}),
        encoding="utf-8")
    assert frpa.load_title_only_verified(p) == {"A1": {"u1", "u2"}, "A2": {"u3"}}


def test_verified_list_has_no_rejected_labels():
    # 確認済みリストに、目視・推定のどちらかで別商品/判定不能とした組を入れない
    path = Path(__file__).resolve().parents[2] / "data" / "title_only_verified.json"
    verified = {(r["asin"], r["url"])
                for r in json.loads(path.read_text(encoding="utf-8"))["verified"]}
    assert verified
    rejected = {(r["asin"], r["url"])
                for f in ("filter_strict2_title_only_labels.jsonl",
                          "filter_strict2_title_only_labels_8320.jsonl")
                for r in _load_jsonl(FIXTURES / f) if r["label"] != "same_product"}
    assert not verified & rejected


# --------------------------------------------------------------------------
# allows_title_only_path (#8162 案B/C, 段階3): ASIN 単位の一般語/シリーズ名
# ゲート。ラベル付き集合 (#8122 で目視判定した 282 件) と、その raw プール
# (title_chunks に一致する候補のみに絞ったもの) を fixture として固定する。
# 出典: omcha-ops/exchange/2026-09-24-amazon8162-strict2-labels
# (#8122 のマージコミット 8e8ac6a7c8 時点)。
# --------------------------------------------------------------------------

def _load_jsonl(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


_LABELS = _load_jsonl(FIXTURES / "filter_strict2_title_only_labels.jsonl")
_POOL_ROWS = _load_jsonl(FIXTURES / "filter_strict2_title_only_pool.jsonl")
_AMAZON_TITLES = {r["asin"]: r["amazon_title"]
                  for r in _load_jsonl(FIXTURES / "filter_strict2_title_only_amazon_titles.jsonl")}

_POOL_BY_ASIN: dict[str, list[str]] = defaultdict(list)
_TARGET_BY_ASIN: dict[str, str] = {}
for _row in _POOL_ROWS:
    _POOL_BY_ASIN[_row["asin"]].append(_row["video_title"])
    _TARGET_BY_ASIN[_row["asin"]] = _row["target_title"]


def _gate_enabled(asin: str) -> bool:
    target = _TARGET_BY_ASIN.get(asin)
    if not target:
        return False
    chunks = frpa.title_chunks(target)
    return frpa.allows_title_only_path(
        chunks, _POOL_BY_ASIN.get(asin, []), _AMAZON_TITLES.get(asin, ""))


def test_gate_labels_fixture_matches_committed_additions_exactly():
    # additions.jsonl (母艦への受け渡し、282件) と (asin,url) で 282/282 一致する
    # ことは母艦で確認済み (#8162 コメント)。fixture 側の件数だけ固定しておく。
    assert len(_LABELS) == 282
    labels = {l["label"] for l in _LABELS}
    assert labels == {"same_product", "other_product", "unknown"}


# #8320 残件1: title_only 解禁の受け入れ条件 (公開済み × youtube_embeds 空) の
# 対象のうち、上の 282 件に無かった 20 件 (main f3723b763d 時点)。動画タイトル
# だけで判定した推定ラベルで、人の目視ではない。閾値校正 (上の 282 件) には
# 混ぜない。
_LABELS_8320 = _load_jsonl(FIXTURES / "filter_strict2_title_only_labels_8320.jsonl")


def test_labels_8320_fixture_is_disjoint_from_calibration_set():
    assert len(_LABELS_8320) == 20
    assert {l["label"] for l in _LABELS_8320} <= {"same_product", "other_product", "unknown"}
    assert {l["kind"] for l in _LABELS_8320} == {"youtube"}
    keys = [(l["asin"], l["url"]) for l in _LABELS_8320]
    assert len(set(keys)) == len(keys)
    assert not set(keys) & {(l["asin"], l["url"]) for l in _LABELS}


def test_gate_reduces_other_product_errors_by_three_quarters():
    # 現在の閾値 (TOY_CONTEXT_MIN_RATIO=0.01, SERIES_CONTINUATION_MIN_ITEMS=5) の
    # 回帰テスト。閾値やヒューリスティックを変えて誤りが増えたらここで落ちる。
    same_kept = same_total = other_kept = other_total = 0
    for l in _LABELS:
        enabled = _gate_enabled(l["asin"])
        if l["label"] == "same_product":
            same_total += 1
            same_kept += enabled
        elif l["label"] == "other_product":
            other_total += 1
            other_kept += enabled
    assert same_total == 257 and other_total == 20
    # other_product (誤り) の残存はラベル付き集合の 25% (5/20) を超えない
    assert other_kept <= 5
    # same_product (真陽性) は 70% 以上残す (75.1% = 193/257 を実測)
    assert same_kept >= 180


@pytest.mark.parametrize("asin", [
    "B0CRVH975W",  # スクイッシュ → 釣具のルアー
    "B0D5XS2X2P",  # スカイチーム → 航空連合
    "B0DQ8LWG4H",  # KIKKA → BGM
    "B089YXV214",  # にぎにぎおすしやさん → グミ
    "4344790936",  # さんかくパズル → マリオパーティ
])
def test_gate_disables_general_word_targets(asin):
    # 案B: raw プールに「おもちゃの文脈」が一切無いターゲットは無効化される。
    assert not _gate_enabled(asin)


@pytest.mark.parametrize("asin", [
    "B097BMF5DN",  # ミュウミュウおすわりぬいぐるみ (案A の代表例)
    "B003I4DTM6",  # リズムあそびいっぱいマジカルバンド (ディズニーで toy context)
    "B00370BTAA",  # ポカポンゲーム
])
def test_gate_keeps_known_positive_targets(asin):
    assert _gate_enabled(asin)


# --------------------------------------------------------------------------
# #8320: KNOWN_BRANDS 内の表記ゆれ (レゴ⇔LEGO 等) を同じブランドとして照合する
# --------------------------------------------------------------------------

def test_brand_keys_merges_aliases_and_ignores_ascii_case():
    assert frpa.brand_keys("Opening a Lego Duplo 10465") == {"レゴ"}
    assert frpa.brand_keys("レゴ デュプロ") == {"レゴ"}
    assert frpa.brand_keys("公文 くるくるチャイム") == {"くもん"}
    assert frpa.brand_keys("JOYREAL Busy Board") == {"ジョイレア"}


@pytest.mark.parametrize("target,video", [
    # 本番の per_asin raw から: 型番 + (表記の違う) ブランドで一致する
    ("レゴ デュプロ ミッキーマウス クラブハウス 10465", "Opening a Lego Duplo 10465 😭"),
    ("レゴ シティ ライド ポリストラック 60481", "LEGO CITY Rides Police Truck LEGO SET 60481"),
    ("くもん くるくるチャイム", "公文　くるくるチャイムで遊んでみた　#PR_affiliate"),
])
def test_brand_alias_passes_same_product(target, video):
    assert _passes(target, video)


def test_brand_alias_still_rejects_other_model():
    assert not _passes("レゴ デュプロ ミッキーマウス クラブハウス 10465",
                       "LEGO DUPLO - Wild Animal Families 10446 #lego #duplo")


# --------------------------------------------------------------------------
# #8320: KNOWN_BRANDS に無いブランドの型番単独 strong 化 (youtube の自分向け取得分)
# --------------------------------------------------------------------------

def _model(target: str) -> str:
    return frpa.extract_model_number(target)


@pytest.mark.parametrize("target,video", [
    # 本番の per_asin raw から: 固有の型番 (5 桁 / 英字-数字 / 英数字 4 字以上)
    ("BRIO ドラム 30181", "BRIO - 30181 Musical Drum"),
    ("ナーフ エリート2.0 コマンダー RD-6", "NERF Elite 2.0 Commander RD-6 Blaster Unboxing"),
    ("Hape はじめてのカラフルドミノ E1042", "E1042 DYNAMO DOMINOES"),
    # 弱い型番 (4 桁 / 2 字) はタイトル先頭の語も出ていれば通す
    ("PLANTOYS 6404 ソリッドドラム", "6404 PLANTOYS  SOLID DRUM"),
    ("Dreamegg D3 Pro", "Dreamegg D3 Pro White Noise Machine Review &amp; Demo"),
])
def test_model_alone_strong_accepts_own_fetch(target, video):
    assert frpa._model_alone_strong(target, _model(target), video, True)
    assert not frpa._model_alone_strong(target, _model(target), video, False)


@pytest.mark.parametrize("target,video", [
    ("ランドローバー S2", "1970 Land Rover S2.wmv"),
    ("LaQ ボーナスセット 2025",
     "【組み立て&amp;AIレビュー？】ミニフィグ4体の神セット 2025年1月のマインクラフト新製品 21266"),
    ("BRIO ドラム 30181", "BRIO 301812 Wooden Railway"),
])
def test_model_alone_strong_rejects_weak_or_partial(target, video):
    assert not frpa._model_alone_strong(target, _model(target), video, True)


def test_filter_items_model_alone_requires_own_urls():
    target, video = "BRIO ドラム 30181", "BRIO - 30181 Musical Drum"
    brands, series = frpa.extract_brand_series(target)
    args = ([{"title": video, "url": "u1"}], brands, series, _model(target),
            frpa.tokenize(target), frpa.extract_product_terms(target, brands, series),
            ["title"])
    kw = dict(top_n=3, strict=2, asin_title=target)
    assert frpa.filter_items(*args, **kw, own_urls={"u1"})
    assert not frpa.filter_items(*args, **kw, own_urls={"other"})
    assert not frpa.filter_items(*args, **kw)


# --------------------------------------------------------------------------
# #8320: 番号付きシリーズ表記 (シリーズ29 / Vol.11 / 第3弾) は候補にも同じ番号を要求する
# --------------------------------------------------------------------------

def test_series_numbers_extraction():
    assert frpa._series_numbers("レゴ ミニフィギュア シリーズ29") == {29}
    assert frpa._series_numbers("BX-50 ランダムブースターVol.11") == {11}
    assert frpa._series_numbers("ＣＸ－０５ ランダムブースターＶｏｌ．６") == {6}
    assert frpa._series_numbers("ポケモンカード 第3弾") == {3}
    assert frpa._series_numbers("第3回 大会") == set()
    assert frpa._series_numbers("LEGO Minifigures Series 29 unboxing") == {29}
    assert frpa._series_numbers("レゴ ミニフィギュア") == set()


@pytest.mark.parametrize("video", [
    # 本番の per_asin で採用されていた別商品 (番号が無い)
    "【レゴのガチャガチャ！】LEGO Ideas LEGO Minifigure Capsule Machine 21358 レゴアイデア レゴミニフィギュア",
    "『LEGO 71031 マーベル・スタジオ ミニフィギュアシリーズ』超人気ドラマのキャラクターが勢揃い！",
    # 番号違い
    "LEGO Minifigures Series 27 unboxing レゴ ミニフィギュア",
])
def test_series_number_rejects_other_series(video):
    assert not _passes("レゴ ミニフィギュア シリーズ29", video)


def test_series_number_keeps_same_series():
    assert _passes("レゴ ミニフィギュア シリーズ29", "レゴ ミニフィギュア シリーズ29 全種開封")
    # 本番で採用されている正解 (自分向け取得の型番一致経路で strong)
    target = "BX-50 ランダムブースターVol.11"
    brands, series = frpa.extract_brand_series(target)
    assert frpa.filter_items(
        [{"title": "【開封】入手すらレア過ぎる「BX-50 ランダムブースターVol.11」ベイブレードエックス",
          "url": "u"}],
        brands, series, _model(target), frpa.tokenize(target),
        frpa.extract_product_terms(target, brands, series), ["title"],
        top_n=3, strict=2, asin_title=target, own_urls={"u"})


def test_series_number_model_match_is_exempt():
    # 型番まで一致する候補は番号表記が無くても通す
    assert _passes("レゴ ミニフィギュア シリーズ29 71048", "LEGO 71048 レゴ ミニフィギュア 開封")


# --------------------------------------------------------------------------
# navi-brain#238: 名前と色が同じで版だけ違う別商品 (Ver.REVIVAL と 25th) を弾く
# --------------------------------------------------------------------------

DIGIVICE_REVIVAL = ("[バンダイ(BANDAI)] DIGIVICE Ver.REVIVAL 石田ヤマトカラー 対象年齢 8 才以上 "
                    "| デジモンアドベンチャー（DIGIMON ADVENTURE）")
DIGIVICE_25TH_VIDEO = ("【これはライン超えてます...】デジヴァイス25thの出来が凄すぎる件について "
                       "25th color evolution DXセット石田ヤマトカラー")


def test_edition_marks_extraction():
    assert frpa._edition_marks(DIGIVICE_REVIVAL) == {"ver:revival"}
    assert frpa._edition_marks(DIGIVICE_25TH_VIDEO) == {"25th"}
    assert frpa._edition_marks("ＤＩＧＩＶＩＣＥ　Ｖｅｒ．２．０") == {"ver:2"}
    assert frpa._edition_marks("DIGIVICE Ver.2") == {"ver:2"}
    assert frpa._edition_marks("Ver.1.5") != frpa._edition_marks("Ver.15")
    assert frpa._edition_marks("たまごっち 1st anniversary") == {"1th"}
    assert frpa._edition_marks("20th Anniversary Edition") == {"20th"}
    # 版と無関係な 1 桁の序数・語の一部は印にしない
    assert frpa._edition_marks("1st review 4th grade 2026") == set()
    assert frpa._edition_marks("smooth 300ml version") == set()
    assert frpa._edition_marks("デジヴァイス 石田ヤマトカラー") == set()


def test_edition_mismatch_rejects_other_edition():
    assert not _passes(DIGIVICE_REVIVAL, DIGIVICE_25TH_VIDEO)


def test_edition_same_or_absent_is_kept():
    assert _passes(DIGIVICE_REVIVAL, "DIGIVICE Ver.REVIVAL 石田ヤマトカラー 開封レビュー")
    # 候補に版の印が無いものは通す (拒否にだけ使う)
    assert _passes(DIGIVICE_REVIVAL, "デジヴァイス 石田ヤマトカラー 開封レビュー DIGIVICE")
    assert _passes(DIGIVICE_REVIVAL, "【1st review】DIGIVICE 石田ヤマトカラー 開封レビュー")
