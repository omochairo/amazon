"""navi-brain#164 R2: 商品ページの「購入者の声」(hugo/data/voices/<ASIN>.json) の決まりを検査する。

書式::

    {
      "asin": "B0XXXXXXXX",            # ファイル名と同じ
      "collected_on": "YYYY-MM-DD",    # 声を集めた日
      "show_until": "YYYY-MM-DD",      # この日を過ぎたらページに出さない（集めた日から 1 年以内）
      "origin": "MUSE-003",            # どの調査から来たか（成果の記録 R3 で数える）
      "subject": "",                   # 声が商品そのものでなくシリーズ全体のときに書く（空でよい）
      "scope": "Instagram・Threads・X の投稿と、…",   # どこから集めたか（出典の種類）
      "excluded_promotions": 2,        # 数えなかった宣伝の投稿の数
      "good": [{"text": "...", "count": 4, "where": "Instagram の実演動画"}],
      "concerns": [...],               # 不満も載せる。good・concerns・age のどれか 1 つに声があればよい
      "searched_posts": 17,            # 任意（5 以上）。不満も探したときの投稿の数。不満が空なら、ページに
                                       # 「見つかっていません（17 件の投稿を確認）」と出る（navi-brain#185 D6）。
                                       # 無ければ「まだ紹介できる声がありません」と出る
      "age": [...],                    # 年齢の実感（任意）
      "people": 2,                     # 任意。声を寄せた人の数。3 人未満なら「まだ声が少ない」と出る
      "links": [{"label": "楽天市場", "url": "https://review.rakuten.co.jp/..."}]   # 任意。くわしいレビューの送り先
    }
"""
import datetime as dt
import json
import pathlib
import re
import urllib.parse

import pytest

REPO = pathlib.Path(__file__).resolve().parents[2]
VOICES = REPO / "hugo" / "data" / "voices"
FILES = sorted(VOICES.glob("*.json"))
# 記事がまだ無い商品の声 (記事レーンの素材・navi-brain#185 U3)。記事ができたら hugo/data/voices へ移す。
# ページには出ないが、書き手に渡して記事の判断に使うので、決まりはページの声と同じにする
MATERIALS = sorted((REPO / "data" / "raw" / "per_asin").glob("*/muse_voices.json"))
# 読む人が引っかかる言い方（navi-brain#164 R2）と、個別の値引きの断定（#6285）
BANNED = ("未確認", "要確認", "未検証", "真偽", "噂", "値引き", "割引", "% OFF", "%OFF")
GROUPS = ("good", "concerns", "age")
# くわしいレビューの送り先にしてよい店（amazon-home-ops の muse_voices.REVIEW_HOSTS と同じ）
REVIEW_HOSTS = {"review.rakuten.co.jp": "楽天市場", "www.yodobashi.com": "ヨドバシ", "kakaku.com": "価格.com",
                "review.kakaku.com": "価格.com", "shopping.yahoo.co.jp": "Yahoo!ショッピング",
                "www.biccamera.com": "ビックカメラ", "www.monotaro.com": "モノタロウ"}
MIN_SEARCHED_POSTS = 5   # 「不満は見つかっていません」と書くのに要る、探した投稿の数


def _live_asins() -> set[str]:
    out = set()
    for f in (REPO / "data" / "articles").glob("*.json"):
        m = re.search(r"-(B0[A-Z0-9]{8})$", f.stem)
        if m:
            out.add(m.group(1))
    return out


def test_there_is_at_least_one_voices_file():
    assert FILES, "hugo/data/voices/ が空（R2 の最初の 1 商品が消えている）"


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.stem)
def test_voices_file_follows_the_rules(path):
    d = json.loads(path.read_text(encoding="utf-8"))
    assert d["asin"] == path.stem
    assert d["asin"] in _live_asins(), "記事の無い商品の声（ページに出ない）"
    _check_rules(d)


@pytest.mark.parametrize("path", MATERIALS, ids=lambda p: p.parent.name)
def test_voices_material_follows_the_rules(path):
    d = json.loads(path.read_text(encoding="utf-8"))
    assert d["asin"] == path.parent.name
    _check_rules(d)


def _check_rules(d):
    collected = dt.date.fromisoformat(d["collected_on"])
    until = dt.date.fromisoformat(d["show_until"])
    assert collected < until <= collected + dt.timedelta(days=366), "show_until は集めた日から 1 年以内"
    assert re.fullmatch(r"MUSE-\d{3,}", d["origin"]) or d["origin"] == "manual"
    assert d["scope"].strip()
    assert isinstance(d["excluded_promotions"], int) and d["excluded_promotions"] >= 0
    assert any(d.get(g) for g in GROUPS), "声が 1 件も無い"
    searched = d.get("searched_posts")
    if searched is not None:
        assert isinstance(searched, int) and not isinstance(searched, bool) and searched >= MIN_SEARCHED_POSTS
    if "people" in d:
        assert type(d["people"]) is int and d["people"] >= 1
    for x in d.get("links", []):
        assert set(x) == {"label", "url"}
        u = urllib.parse.urlsplit(x["url"])
        assert u.scheme == "https" and REVIEW_HOSTS.get(u.hostname) == x["label"], f"送り先に使えない URL: {x['url']}"
    for g in GROUPS:
        for row in d.get(g, []):
            assert set(row) == {"text", "count", "where"}
            assert isinstance(row["count"], int) and row["count"] >= 1
            assert row["where"].strip()
            text = row["text"]
            assert 8 <= len(text) <= 80, f"要点は短く自分の言葉で: {text}"
            assert "http" not in text and "@" not in text, "URL・アカウント名を載せない"
            assert not re.search(r"[「『].{16,}[」』]", text), "16 字を超える引用（丸写し）をしない"
    blob = json.dumps(d, ensure_ascii=False)
    for w in BANNED:
        assert w not in blob, f"使わない言い方: {w}"
    sources = [d["scope"]] + [row["where"] for g in GROUPS for row in d.get(g, [])]
    assert not any(re.search("amazon|アマゾン", x, re.I) for x in sources), "Amazon のレビューは声の出典に使わない"
    assert not re.search(r"[0-9０-９,]+\s*円", blob), "価格を書かない（値は記事本文の工程で公式と照らす）"


def test_partial_hides_expired_voices():
    """show_until を過ぎた声を出さない判定が partial にあること（取り下げの決まり）。"""
    src = (REPO / "hugo" / "layouts" / "partials" / "buyer_voices.html").read_text(encoding="utf-8")
    assert "show_until" in src and 'now.Format "2006-01-02"' in src
    assert "searched_posts" in src and "見つかっていません" in src
    single = (REPO / "hugo" / "layouts" / "posts" / "single.html").read_text(encoding="utf-8")
    assert 'partial "buyer_voices.html"' in single


def test_partial_sends_readers_to_full_reviews():
    """声の要点だけで決められない人の行き先と、片方の声が無いときの書き方が部品にある。"""
    t = (REPO / "hugo" / "layouts" / "partials" / "buyer_voices.html").read_text(encoding="utf-8")
    assert "(or $v.good $v.concerns $v.age)" in t
    assert "不満が無いという意味ではありません" in t
    assert "range $v.links" in t and "#customerReviews" in t
    single = (REPO / "hugo" / "layouts" / "posts" / "single.html").read_text(encoding="utf-8")
    assert '"amazonReviews" (strings.Contains (string .Content) "#customerReviews")' in single
