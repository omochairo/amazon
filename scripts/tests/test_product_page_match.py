"""product_page_match のテスト。題は実際の商品と、agy が挙げた出典のページから取った。"""
import pytest

from scripts.product_page_match import Catalog, ProductPageMatcher, load_catalog_titles

TJB01 = "タカラトミー(TAKARA TOMY) トミカ ジョブレイバー TJB01 ポリスブレイバー 日産 NISSAN GT-R パトロールカー ミニカー"
ONIGIRI = "エド・インター えほんトイっしょ おこめくんとママのおにぎりやさん"
GIGA = "タカラトミー『 トミカ No.101 いすゞ ギガ ダンプカー (箱) 』 ミニカー 車 おもちゃ 3歳以上"
SPEC = "RiZKiZ マグネットブロック スロープ付きセット 154ピース 【ギフト包装】 知育玩具 おもちゃ"
MOUNT = "吸盤マウント EK7000/Braveシリーズ対応 カメラ"
TOY = "Toy Story 4 フィギュア"
HERO = "ウルトラヒーローシリーズ01ウルトラマン"
SERIES = [f"タカラトミー トミカ ジョブレイバー 車両{i} マグネットブロック ミニカー おもちゃ" for i in range(5)] + [
    f"ウルトラヒーローシリーズ{i}" for i in range(20, 25)]
CATALOG = Catalog([t.lower() for t in [TJB01, ONIGIRI, GIGA, SPEC, MOUNT, TOY, HERO, *SERIES]])
BRANDS = {SPEC: ("RiZKiZ",)}


@pytest.mark.parametrize("title, page, want", [
    (TJB01, "トミカ ジョブレイバー TJB-01 を買いました", True),  # 型番 (ハイフンの有無は問わない)
    (TJB01, "トミカ「ジョブレイバー(救急車)」はすぐ壊れた タカラトミー", False),  # 同じシリーズの別の車
    (TJB01, "トミカ ジョブレイバー TJB010 の話", False),  # 型番の途中までの一致
    (TJB01, "トミカ ジョブレイバー TJB12 ファイヤブレイバー", False),  # 型番の頭だけ同じ
    (TJB01, "トミカ ジョブレイバー TJB01DX のレビュー", False),
    (TJB01, "トミカ TJB01 のレビュー", True),
    (SPEC, "RiZKiZ マグネットブロック 60ピース", False),  # 同じメーカーの別の商品
    (TOY, "映画のあとに買った Toy Story 4 のフィギュア", True),  # 数字で終わる英語の名前
    (HERO, "ウルトラヒーローシリーズ一覧。今回はシリーズ01ウルトラマン", True),
    (TJB01, "部品表 TJB01 M4 bolt", False),  # 型番だけで、商品名の語が無い
    (ONIGIRI, "【GENI】おこめくんと ママの おにぎりやさん｜通販", True),  # ひらがなの名前・空白の違い
    (GIGA, "No.101 いすゞ ギガ ダンプカー | 親トミカ", True),  # 短い語の並び
    (GIGA, "トミカ いすゞ エルフ ダンプカー ミニカー", False),
    (SPEC, "RiZKiZ お絵描きボード スロープ付き 154ピース", False),  # 仕様の語しか合わない
    (MOUNT, "アクションカメラ EK7000 のレビュー", False),  # 取り付ける相手の機種のページ
    (TJB01, "", False),
])
def test_matches(title, page, want):
    assert ProductPageMatcher(title, CATALOG, brands=BRANDS.get(title, ())).matches(page) is want


def test_jan_alone_identifies_the_product():
    m = ProductPageMatcher(TJB01, CATALOG, jan="4904810945086")
    assert m.matches("商品コード 4904810945086")


def test_maker_name_alone_is_not_the_product_name():
    """カタログに少ししか無いメーカーの名前は珍しい文字列になるが、商品名ではない。"""
    title = "サンスマイル レールキューブ"
    page = "サンスマイルの別の商品"
    assert ProductPageMatcher(title, CATALOG, brands=("サンスマイル",)).matches(page) is False


def test_load_catalog_titles_skips_broken_files(tmp_path):
    for name, body in (("B01", '{"item": {"title": "ＡＢＣ くるま"}}'), ("B02", "{"), ("B03", '{"item": null}')):
        (tmp_path / name).mkdir()
        (tmp_path / name / "amazon.json").write_text(body, encoding="utf-8")
    assert load_catalog_titles(tmp_path) == ["abc くるま"]
