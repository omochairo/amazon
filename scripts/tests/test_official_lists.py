"""日本玩具協会の会員の写し (navi-brain#293)。取れない日・形が変わった日に、前の写しを壊さないこと。"""
from __future__ import annotations

import pathlib
import sys
from datetime import date
from http.client import IncompleteRead

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import official_lists as ol  # noqa: E402

PAGE = "<ul>" + "".join(f"<li>(株)会社{i}</li>" for i in range(150)) + "<li>レゴジャパン(株)</li><li>会員一覧</li></ul>"


def run(root, day, page=PAGE):
    seen = []

    def get(url):
        seen.append(url)
        if isinstance(page, Exception):
            raise page
        return page
    return ol.update(root, today=day, get=get), seen


def test_parse():
    got = ol.parse_members("<li>レゴジャパン(株)</li><!-- <li>(株)見本</li> --><a>会員一覧</a><td> ハズブロジャパン(同) </td>")
    assert got == ["ハズブロジャパン(同)", "レゴジャパン(株)"]


def test_update_then_rests_for_a_month(tmp_path):
    (tmp_path / "data").mkdir()
    assert run(tmp_path, date(2026, 12, 28))[1] == [ol.MEMBERS_URL]
    d = ol.load(tmp_path)
    assert len(d["members"]) == 151 and d["checked_on"] == "2026-12-28"
    assert run(tmp_path, date(2027, 1, 20))[1] == []
    assert run(tmp_path, date(2027, 1, 27))[1] == [ol.MEMBERS_URL]


def test_a_bad_day_keeps_the_old_copy_and_tries_again(tmp_path):
    (tmp_path / "data").mkdir()
    run(tmp_path, date(2026, 12, 28))
    old, later = ol.load(tmp_path), date(2027, 2, 1)
    for bad in ("<html>工事中</html>", IncompleteRead(b""), OSError("404")):
        (ok, msg), _ = run(tmp_path, later, bad)
        assert not ok and "会員" in msg and ol.load(tmp_path) == old      # 日付も進めないので、次の回でまた見る
    assert run(tmp_path, later)[0][0] and ol.load(tmp_path)["checked_on"] == "2027-02-01"


def test_the_committed_copy_is_complete():
    d = ol.load()
    assert len(d["members"]) >= ol.MIN_MEMBERS and "レゴジャパン(株)" in d["members"]
