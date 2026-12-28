"""賞のデータベース (navi-brain#293)。ページの読み取り・取れない日に前の写しを壊さないこと・印の文。"""
from __future__ import annotations

import json
import pathlib
import sys
from datetime import date

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import awards as aw  # noqa: E402

NEW = """<h1>日本おもちゃ大賞2026の結果</h1><div class="entry-content"><h3>[大 賞]ぶんぶんゴマ</h3>
<a href="https://www.example.com/dp/B0GOMA0001?tag=x">見る</a><a href="https://toy.example/?jancode=4900000000001">公式</a>
<table><tr><td>メーカー</td><td>㈱あ</td></tr></table><h3>[優秀賞]つみき&amp;ボール</h3>
<table><tr><td>メーカー</td><td>い社</td></tr></table><h3>関連記事</h3></div>"""
OLD = """<h1>日本おもちゃ大賞2016の結果</h1><div class="entry-content"><table><tr><th>賞</th><th>写真</th><th>商品名</th><th>会社</th></tr>
<tr><td>大賞</td><td>–</td><td>こま</td><td>㈱う</td></tr><tr><td>優秀賞</td><td>けん玉</td><td>㈱え</td></tr></table></div>"""
EHON = """<h2 class="wp-block-heading">第18回MOE絵本屋さん大賞2025 受賞作品</h2><h3>第1位</h3>
<a href="/book/isbn-9784000000017/"><h4 class="title">ねこ</h4>
<div class="metadata"><span>あさひ</span><span>い書店</span><div class="target-age"></div></div></a>
<h2>第12回リブロ絵本大賞 受賞作品</h2><h3>大賞（同時受賞）</h3><a href="/book/isbn-9784000000024/"><h4 class="title">いぬ</h4>
<div class="metadata"><span>う</span><span>え社</span><div class="target-age"></div></div></a>
<p>この絵本特集をシェア</p><a href="/book/isbn-9784000000031/"><h4 class="title">広告</h4>
<div class="metadata"><span>x</span><span>y</span><div class="target-age"></div></div></a>"""


def test_parse_toyaward():
    assert aw.parse_toyaward(NEW) == [[2026, "大賞", "ぶんぶんゴマ", "㈱あ", ["4900000000001", "B0GOMA0001"]],
                                      [2026, "優秀賞", "つみき&ボール", "い社", []]]
    assert aw.parse_toyaward(OLD) == [[2016, "大賞", "こま", "㈱う", []], [2016, "優秀賞", "けん玉", "㈱え", []]]
    assert aw.parse_toyaward("<html>工事中</html>") == []


def test_parse_goodtoy():
    page = ("<li><h4>ジスター</h4>\n<!-- ★おもちゃ名<br> -->\n<p>株式会社GNO（長崎県）</p></li>"
            "<h4></h4><h4>ページをスワイプしてください。</h4>")
    assert aw.parse_goodtoy(page, 2021) == [[2021, "", "ジスター", "株式会社GNO（長崎県）", []]]


def test_parse_kidsdesign_and_gooddesign():
    data = {"last_page": 3, "data": [{"year": 2014, "work_name": "お米のねんど", "corporation": "銀鳥産業株式会社"}]}
    page = f"x\nconst shDatas = JSON.parse({json.dumps(json.dumps(data))});\n"
    assert aw.parse_kidsdesign(page) == ([[2014, "", "お米のねんど", "銀鳥産業株式会社", []]], 3)
    with pytest.raises(ValueError):
        aw.parse_kidsdesign("<html></html>")
    hit = {"content": {"year": 2010, "properName": {"ja": "プラズマカー"}, "generalName": {"ja": "乗り物"},
                       "companies": [{"name": {"ja": "ラングスジャパン"}}], "businessOwner": None}}
    raw = json.dumps({"_embedded": {"searchHitList": [hit]}, "page": {"totalPages": 7}})
    assert aw.parse_gooddesign(raw) == ([[2010, "", "プラズマカー", "ラングスジャパン", []]], 7)


def test_parse_spieldesjahres():
    raw = ("\n|-\n|2024年\n|[[スカイチーム]]\n|{{Lang-en-short|Sky Team}}<ref>x</ref>\n|作者\n=== エキスパート賞 ===\n"
           "|-\n|2011年\n|{{仮リンク|世界の七不思議 (ボードゲーム)|en|7 Wonders|label=世界の七不思議}}\n|7 Wonders\n")
    got = aw.parse_spieldesjahres(raw)
    assert [(r[0], r[1]) for r in got] == [(2024, ""), (2011, "エキスパート賞")]
    assert got[0][2] == "スカイチーム / Sky Team" and got[1][2] == "世界の七不思議 / 7 Wonders"


BOKU = """<section class="yr" id="y2014"><h3 class="yr-h"><b>2014</b>年</h3><article class="g c-v1"><span class="cat c-v1">投票部門 大賞</span>
<h4 class="g-name"><span class="nm">宝石の</span><span class="nm">煌き</span></h4><p class="g-orig"><span>日本のゲーム</span>Splendor</p></article>
<p class="r-h">投票部門の2位～10位</p><ol><li><span class="r-k">6位</span><a class="r-n" href="#x">犯人は踊る</a><span class=r-pt>9点</span></li>
<li><span class="r-k">11位</span><span class="r-n">圏外</span></li></ol><p class="r-h">ゆうもあ賞のノミネート作品</p><ol><li>
<span class="r-k minor">ノミネート</span><span class="r-n">候補</span></li></ol><p class="r-h">「同人ゲーム」カテゴリーの参考順位</p>
<ol><li><span class="r-k">1位</span><span class="r-n">犯人は踊る</span></li><li><span class="r-k">2位</span><span class="r-n">参考</span></li></ol></section>
<section class="yr" id="y2006"><p class="r-h">ノミネート</p><article class="g"><span class="cat">子どもゲーム部門 大賞</span><h4 class="g-name">レース</h4></article>
<p class="r-h">海外ゲーム・入門者部門の2位から</p><li><span class="r-k">2位</span><span class="r-n">クラウド9</span></li></section>"""


def test_boku_reads_prizes_and_leaves_out_nominees():
    assert aw._boku("x")(lambda url: BOKU, []) == [
        [2014, "大賞", "宝石の煌き / Splendor", "", []], [2014, "6位", "犯人は踊る", "", []],
        [2006, "子どもゲーム部門 大賞", "レース", "", []], [2006, "入門者部門 2位", "クラウド9", "", []]]
    assert aw._boku("x")(lambda url: "<html>工事中</html>", []) == []


@pytest.mark.parametrize("said, want", [
    ("参考", None), ("11位タイ", None), ("ゆうもあ賞", "ゆうもあ賞"), ("投票部門 大賞・ゆうもあ賞", "大賞"), ("10位", "10位"), ("11位", None), ("ノミネート", None),
    ("キッズ部門", "キッズ部門 1位"), ("キッズ", "キッズ部門 入賞"), ("2人用", "2人用部門"), ("ライト級", "ライト級")])
def test_boku_rank(said, want):
    assert aw._boku_rank("", said) == want


def test_boku_can_read_one_section_as_its_own_award():
    page = "".join(f'<section class="yr" id="y2018"><article><span class="cat">{c}</span><h4 class="g-name">{n}</h4></article></section>'
                   for c, n in (("大賞", "アズール"), ("キッズ", "きらめく財宝")))
    assert aw._boku("x", "キッズ")(lambda url: page, []) == [[2018, "", "きらめく財宝", "", []]]


def test_mensa_takes_japanese_names_only_on_the_first_run():
    wiki = ("{| class\n!Year\n|-\n|1997\n|[[Chicago]]\n|\n* ''[[Rush Hour (board game)|Rush Hour]]''\n* ''Duo'' (game)\n"
            "|-\n|2025<ref name=\"a\" />\n|[[Portland]]\n|\n* ''HUTAN''[http://x.example y]\n|}\n== External links ==\n* [http://x List]")
    ja = "<th>1997年　メンサセレクト Mensa Select</th><td>ラッシュアワー　Rush Hour<br />　Sagarian<br />デュオ（Duo）</td>"
    asked = []

    def get(url):
        asked.append(url)
        return wiki if "wikipedia" in url else ja
    assert aw._mensa(get, [1990, 2026]) == [[1997, "", "ラッシュアワー / Rush Hour", "", []], [1997, "", "デュオ / Duo", "", []],
                                            [2025, "", "HUTAN", "", []]]
    asked.clear()
    for years in ([2025, 2026], [2027, 2028]):      # 一覧に載るのが遅れても「取れなかった」にしない
        assert aw._mensa(get, years) == [[2025, "", "HUTAN", "", []]]
    assert len(asked) == 2
    with pytest.raises(ValueError):                 # 日本語の題が全部消えた写しで上書きしない
        aw._mensa(lambda url: wiki if "wikipedia" in url else "<html>404</html>", [1990, 2026])


def test_jelly_reads_only_the_grand_prize_and_waits_for_this_year():
    pages = {2019: "<p>2019年の「ジェリー大賞」は「 ディセプション 」に決定いたしました！</p>",
             2020: "<p>2020年のジェリー大賞は…… <strong>該当なし</strong> です！！</p><h3>渋谷本店賞</h3>",
             2021: "<p>2021年のジェリー大賞は「<strong> スパイシー </strong>」に決定いたしました！！</p><h3>渋谷本店賞</h3><h4>別</h4>"}

    def get(url):
        y = int(url[-4:])
        if y not in pages:
            raise OSError("404")
        return pages[y]
    assert aw._jelly(get, [2021, 2022]) == [[2021, "", "スパイシー", "", []]]
    del pages[2021]                                 # 去年は該当なし、今年はまだ。それでも「取れなかった」にしない
    assert aw._jelly(get, [2020, 2021]) == [[2019, "", "ディセプション", "", []]]
    with pytest.raises(OSError):
        aw._jelly(get, [2021, 2022])
    pages[2021] = "<p>作り替え中。2020年は該当なし</p>"
    with pytest.raises(ValueError):
        aw._jelly(get, [2021, 2022])


def test_parse_ehon_reads_the_round_the_rank_and_the_isbn():
    assert aw.parse_ehon(EHON) == [[2025, "1位", "ねこ", "い書店", ["9784000000017"]],
                                   ["第12回", "大賞", "いぬ", "え社", ["9784000000024"]]]


@pytest.mark.parametrize("rank, part, want", [
    ("第1位 大賞", "", "大賞"), ("第9位（準大賞）", "", "9位"), ("9位 準大賞", "", "準大賞"), ("第3位", "新人賞", "新人賞 3位"),
    ("新人賞", "新人賞", "新人賞"), ("日本絵本賞大賞", "", "大賞"), ("日本絵本賞", "", ""), ("受賞者：山田 花子", "", "")])
def test_ehon_rank(rank, part, want):
    assert aw._ehon_rank(rank, part) == want


def test_parse_ehon_does_not_take_the_title_of_the_next_book():
    """表紙の画像が無い本は題が p にある。題が読めない本に、次の本の題を付けない。"""
    first = '<h4 class="title">ねこ</h4>'
    assert aw.parse_ehon(EHON.replace(first, '<p class="title">ねこ</p>')) == aw.parse_ehon(EHON)
    assert [(r[2], r[4]) for r in aw.parse_ehon(EHON.replace(first, ""))] == [("いぬ", ["9784000000024"])]


def test_a_round_cut_at_the_page_end_is_not_read():
    """新しい 2 回分だけ取り直すとき、頁の終わりで切れた回で前の写しを減らさない。"""
    def page(*years):
        return '<a href="?page=2"></a><a href="?page=3"></a>' + "".join(EHON.partition("<h2>")[0].replace("2025", str(y)) for y in years)
    asked = []

    def get(url):
        asked.append(url)
        return page(2025, 2024) if len(asked) == 1 else page(2023)
    got = aw._ehon("x")(get, [2025, 2026])
    assert {r[0] for r in got} == {2025, 2024} and len(asked) == 2


def test_places_after_ten_are_not_prizes():
    assert aw.parse_ehon(EHON.replace("第1位", "第17位"))[0][2] == "いぬ"


@pytest.mark.parametrize("head, want", [("第56回（令和7年）", 2025), ("第2回（昭和46年）", 1971), ("（平成元年度）", 1989),
                                        ("第13回リブロ絵本大賞", "第13回"), ("はじめに", 0)])
def test_round(head, want):
    assert aw._round(head) == want


@pytest.mark.parametrize("mark, want", [
    (["toyaward", 2024, "大賞", 0], "日本おもちゃ大賞2024 大賞"), (["goodtoy", 2023, "", 1], "グッド・トイ2023 受賞（シリーズ）"),
    (["libro", "第13回", "大賞", 0], "第13回リブロ絵本大賞 大賞"), (["moe", 2022, "1位", 0], "MOE絵本屋さん大賞2022 1位")])
def test_label(mark, want):
    assert aw.label(mark) == want


def test_marks_put_the_top_prizes_first(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "award_marks.json").write_text(json.dumps({"marks": {"B0A": [
        ["goodtoy", 2021, "", 0], ["moe", 2022, "11位", 0], ["libro", "第13回", "大賞", 0], ["tsutaya", 2022, "1位", 0],
        ["yochien", 2010, "準大賞", 0], ["やめた賞", 2020, "大賞", 0]]}}), encoding="utf-8")
    assert [m[0] for m in aw.marks_of("B0A", tmp_path)] == ["tsutaya", "libro", "goodtoy", "moe", "yochien"]
    assert aw.marks_of("B0B", tmp_path) == [] == aw.marks_of("B0A", tmp_path / "無い場所")
    (tmp_path / "data" / "award_marks.json").write_text("{", encoding="utf-8")
    aw.forget()
    with pytest.raises(RuntimeError):      # 黙って空にすると、全部の印が一度に消える
        aw.marks_of("B0A", tmp_path)


def test_merge_replaces_the_years_it_read_and_keeps_a_year_that_shrank():
    old = [[2024, "", f"a{i}", "", []] for i in range(10)] + [[2025, "", f"b{i}", "", []] for i in range(10)]
    new = [[2025, "", "b0", "", []]] + [[2026, "", "c", "", []]] * 2
    rows, short = aw.merge(old, new)
    assert short == [2025] and rows == old + [[2026, "", "c", "", []]]
    rows, short = aw.merge(old, [[2025, "", f"d{i}", "", []] for i in range(8)])
    assert not short and [r[2] for r in rows if r[0] == 2025] == [f"d{i}" for i in range(8)]


def test_update_rests_for_a_month_and_a_bad_day_keeps_the_old_copy(tmp_path, monkeypatch):
    calls = []

    def read(get, years):
        calls.append(years)
        return get(years)
    monkeypatch.setattr(aw, "AWARDS", {"goodtoy": aw.Award("グッド・トイ", False, 2000, read)})

    def rows(years):
        return [[y, "", f"{y}-{i}", "あ", []] for y in years for i in range(10)]
    day = date(2026, 12, 28)
    assert aw.update(tmp_path, today=day, get=rows)[0] and calls == [list(range(2000, 2027))]      # 初回は全部
    assert aw.update(tmp_path, today=date(2027, 1, 20), get=rows)[0] and len(calls) == 1
    old = aw.load("goodtoy", tmp_path)

    def broken(years):
        raise OSError("404")
    for bad in (broken, lambda y: [], lambda y: rows([2026])[:3]):
        ok, said = aw.update(tmp_path, today=date(2027, 2, 1), get=bad)
        assert not ok and "グッド・トイ" in said and aw.load("goodtoy", tmp_path) == old      # 日付も進めない
    assert calls[-1] == [2026, 2027]
    assert aw.update(tmp_path, today=date(2027, 2, 1), get=rows)[0]
    assert len(aw.load("goodtoy", tmp_path)["rows"]) == 280


def test_the_committed_lists_are_complete():
    for key, a in aw.AWARDS.items():
        d = aw.load(key)
        assert d["rows"] and d["checked_on"], key
        for year, _, name, _, ids in d["rows"]:
            assert year and name and isinstance(ids, list), (key, name)
        if a.book:
            assert all(len(r[4]) == 1 and r[4][0].startswith("978") for r in d["rows"]), key
    toys = aw.load("toyaward")["rows"]
    assert {r[0] for r in toys} >= set(range(2008, 2027)) - {2020} and len(toys) >= 600
    assert {r[0] for r in aw.load("goodtoy")["rows"]} >= set(range(2000, 2027))
    assert not any("グランドモールトミカビル" in r[2] for r in toys)      # 受賞が取り消された品
    kids = aw.load("kinderspiel")["rows"]
    assert len(kids) == len({r[0] for r in kids}) >= 26 and [2003, "", "ねことねずみの大レース / Viva Topo!", "", []] in kids
    assert {r[0] for r in aw.load("nihonboardgame")["rows"]} >= set(range(2002, 2026))
    assert len(aw.load("mensaselect")["rows"]) >= 180 and len(aw.load("goldengeek")["rows"]) >= 180
    assert [2016, "", "ナンジャモンジャ", "", []] in aw.load("jelly")["rows"]
    assert all(sum(r[0] == y for r in aw.load("spielepreis")["rows"]) >= 10 for y in range(1990, 2027))
