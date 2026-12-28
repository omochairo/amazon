"""build_jules_prompt._picture_book_note (#3311 段階 2: 境界の知育絵本の書き分け) のテスト。"""
from __future__ import annotations

import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from build_jules_prompt import _picture_book_note  # noqa: E402


def test_note_for_cloth_book():
    item = {"title": "SASSY サッシー かしゃかしゃぬのえほん 布絵本 知育玩具",
            "browse_nodes": [{"id": "2189087051", "name": "布のおもちゃ", "root": "おもちゃ"}]}
    note = _picture_book_note(item)
    assert "絵本の形をしたおもちゃの書き分け" in note
    # 材料に無いことは書かせない・洗えるか。誤飲の注意は頼まない (navi-brain#287)
    assert "推測で埋めない" in note
    assert "洗える" in note
    assert "誤飲" not in note


def test_no_note_for_other_toys():
    item = {"title": "BRIO 木製レール 新幹線",
            "browse_nodes": [{"id": "466306", "name": "絵本・児童書", "root": "本"}]}
    assert _picture_book_note(item) == ""


def test_no_note_without_item():
    assert _picture_book_note(None) == ""
    assert _picture_book_note({}) == ""
