"""公式の名簿の写し (navi-brain#293)。取れない日・形が変わった日に、前の写しを壊さないこと。"""
from __future__ import annotations

import pathlib
import sys
from datetime import date
from http.client import IncompleteRead

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import official_lists as ol  # noqa: E402

DAY = date(2026, 12, 28)


def toy(title, maker):
    return f'<li><h4>{title}</h4>\n<!-- ★おもちゃ名<br> -->\n<p>{maker}</p></li>'


MEMBERS = "<ul>" + "".join(f"<li>(株)会社{i}</li>" for i in range(150)) + "<li>レゴジャパン(株)</li><li>会員一覧</li></ul>"
YEAR = "".join(toy(f"おもちゃ{i}", "株式会社あ（東京都）") for i in range(20))


def pages(over=None):
    seen = []

    def get(url):
        seen.append(url)
        page = (over or {}).get(url, MEMBERS if url == ol.MEMBERS_URL else YEAR)
        if isinstance(page, Exception):
            raise page
        return page
    return get, seen


def run(root, day=DAY, over=None, **kw):
    get, seen = pages(over)
    return ol.update(root, today=day, get=get, wait=0, **kw), seen


def test_parse():
    page = toy("ジスター", "株式会社GNO（長崎県）") + "<h4></h4><h4>ページをスワイプしてください。</h4>"
    assert ol.parse_goodtoy(page, 2021) == [[2021, "ジスター", "株式会社GNO（長崎県）"]]
    got = ol.parse_members("<li>レゴジャパン(株)</li><!-- <li>(株)見本</li> --><a>会員一覧</a><td> ハズブロジャパン(同) </td>")
    assert got == ["ハズブロジャパン(同)", "レゴジャパン(株)"]


def test_update_then_rests_for_a_month(tmp_path):
    (tmp_path / "data").mkdir()
    _, seen = run(tmp_path)
    assert seen == [ol.MEMBERS_URL, ol.GOODTOY_URL.format(year=2025), ol.GOODTOY_URL.format(year=2026)]
    d = ol.load(tmp_path)
    assert len(d["members"]) == 151 and len(d["goodtoy"]) == 40 and d["checked_on"] == "2026-12-28"
    assert run(tmp_path, date(2027, 1, 20))[1] == []
    assert len(run(tmp_path, date(2027, 1, 27))[1]) == 3


def test_a_bad_day_keeps_the_old_copy_and_tries_again(tmp_path):
    (tmp_path / "data").mkdir()
    run(tmp_path)
    old, later = ol.load(tmp_path), date(2027, 2, 1)
    y26, y27 = (ol.GOODTOY_URL.format(year=y) for y in (2026, 2027))
    (ok, msg), _ = run(tmp_path, later, {ol.MEMBERS_URL: "<html>工事中</html>", y26: IncompleteRead(b""), y27: OSError("404")})
    assert not ok and "会員" in msg and "2026" in msg and "2027" not in msg      # 今年の分は、発表の前なら無くてよい
    assert ol.load(tmp_path) == old                                     # 日付も進めないので、次の回でまた見る
    assert run(tmp_path, later, {y27: OSError("404")})[0][0]
    assert ol.load(tmp_path)["checked_on"] == "2027-02-01" and len(ol.load(tmp_path)["goodtoy"]) == 40


def test_the_committed_copy_is_complete():
    d = ol.load()
    years = {r[0] for r in d["goodtoy"]}
    assert years >= set(range(2000, 2027)) and len(d["goodtoy"]) >= 800 and len(d["members"]) >= ol.MIN_MEMBERS
    assert [2021, "ジスター", "株式会社GNO（長崎県）"] in d["goodtoy"] and "レゴジャパン(株)" in d["members"]
    assert all(title and maker for _, title, maker in d["goodtoy"])
