"""release_tense: 発売日を過ぎた「発売予定」を過去の言い方にする (navi-brain#239)。"""

import datetime as dt
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import release_tense as rt  # noqa: E402

TODAY = dt.date(2026, 12, 4)


@pytest.mark.parametrize("src, want", [
    # 本番の記事 (B0HMZPP98V) の文
    ("タカラトミーから2026年11月21日（土）に発売予定の構築済みデッキです。",
     "タカラトミーから2026年11月21日（土）に発売された構築済みデッキです。"),
    ("本品は2026年11月21日（土）発売予定で、希望小売価格は7,700円です。",
     "本品は2026年11月21日（土）発売で、希望小売価格は7,700円です。"),
    ("2026年11月21日（土）発売予定です。", "2026年11月21日（土）に発売されました。"),
    ("2026年11月発売予定です。", "2026年11月に発売されました。"),
    ("2026年11月発売される新作", "2026年11月に発売された新作"),
    ("2026年4月1日に発売予定で、価格は", "2026年4月1日に発売され、価格は"),
    ("2026年11月21日に発売される新作の構築済みデッキ",
     "2026年11月21日に発売された新作の構築済みデッキ"),
    ("2026年11月21日発売予定のタカラトミー公式デッキ", "2026年11月21日発売のタカラトミー公式デッキ"),
    ("2026年7月25日発売予定", "2026年7月25日発売"),
    # 発売日当日は発売済み
    ("2026年12月4日発売予定", "2026年12月4日発売"),
    # 年月だけは、その月が終わってから
    ("2026年11月発売予定", "2026年11月発売"),
])
def test_past_dates_are_rewritten(src, want):
    assert rt.fix_text(src, TODAY) == want


@pytest.mark.parametrize("src", [
    "2026年12月5日発売予定の新作",          # まだ先
    "2026年12月発売予定",                    # 今月中は直さない
    "発売予定日は2026年11月21日です。",       # 日付が後ろ
    "近日発売予定の新作",                     # 日付が無い
    "2026年2月30日発売予定",                 # ありえない日付は触らない
    "2026年11月21日に発売される予定です",      # 「予定」が後ろに続く
    "2026年11月21日に発売予定だったが延期された",  # 延期の文脈
    "2026年11月21日発売予定日",
])
def test_others_are_left(src):
    assert rt.fix_text(src, TODAY) == src


def test_apply_walks_nested_and_skips_urls():
    data = {
        "narrative": {"why_this_product": ["2026年11月21日に発売予定の構築済みデッキです。", "x"]},
        "faq": [{"answer": "2026年11月21日（土）発売予定です。"}],
        "sources": [{"url": "https://e.x/2026年11月21日発売予定", "claim": "2026年11月21日発売予定"}],
        "n": 3,
    }
    out, n = rt.apply(data, TODAY)
    assert n == 3
    assert out["narrative"]["why_this_product"][0] == "2026年11月21日に発売された構築済みデッキです。"
    assert out["faq"][0]["answer"] == "2026年11月21日（土）に発売されました。"
    assert out["sources"][0]["url"] == "https://e.x/2026年11月21日発売予定"
    assert out["sources"][0]["claim"] == "2026年11月21日発売"


def test_apply_leaves_external_titles():
    data = {
        "news": [{"title": "新作が2026年4月発売予定!! - 電撃"}],
        "youtube_embeds": [{"title": "2026年7月18日発売予定♪ 開封"}],
        "editorial_comment": "2026年7月18日発売予定の新作です。",
        "product": {"name_full": "2026年7月18日発売予定 トミカ", "name": "2026年7月発売予定"},
        "competitive_analysis": [{"name": "2026年7月発売予定の別商品"}],
    }
    out, n = rt.apply(data, TODAY)
    assert n == 1
    assert out["news"][0]["title"] == "新作が2026年4月発売予定!! - 電撃"
    assert out["youtube_embeds"][0]["title"] == "2026年7月18日発売予定♪ 開封"
    assert out["editorial_comment"] == "2026年7月18日発売の新作です。"
    assert out["product"]["name_full"] == "2026年7月18日発売予定 トミカ"
    assert out["competitive_analysis"][0]["name"] == "2026年7月発売予定の別商品"
