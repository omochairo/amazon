"""article_type_report.py (navi-brain#165 T7) のテスト。"""
import json
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import article_type_report as t  # noqa: E402


def _write(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")


def _repo(tmp_path: Path) -> Path:
    arts = tmp_path / "data" / "articles"
    _write(arts / "2026-11-01-B0HAAAAAAA.json", {"product": {"name": "アンパンマン おしゃべりDX", "brand": "タカラトミー"}})
    # 同じ ASIN の古いファイルは読まない (新しい方の名前で判定する)
    _write(arts / "2026-06-01-B0HAAAAAAA.json", {"product": {"name": "古い名前", "brand": ""}})
    _write(arts / "2026-11-02-B07BBBBBBB.json", {"product": {"name": "木のつみき", "brand": "どこかの工房"}})
    _write(arts / "2026-11-03-B0GCCCCCCC.json", {"product": {"name": "アンパンマン互換の基礎板", "brand": ""}})
    ph = tmp_path / "data" / "price_history"
    ph.mkdir(parents=True)
    (ph / "B0HAAAAAAA.jsonl").write_text(
        json.dumps({"source": "amazon", "price": 12000, "availability": "在庫あり。"}) + "\n"
        + json.dumps({"source": "rakuten", "price": 9000}) + "\n"
        + json.dumps({"source": "amazon", "price": None, "availability": "現在在庫切れです。"}) + "\n",
        encoding="utf-8")
    (ph / "B07BBBBBBB.jsonl").write_text(
        json.dumps({"source": "amazon", "price": 2500, "availability": "残り3点"}) + "\n", encoding="utf-8")
    _write(tmp_path / "data" / "character_terms.yaml", {})
    (tmp_path / "data" / "character_terms.yaml").write_text(
        "characters:\n  アンパンマン: [アンパンマン, Anpanman]\n", encoding="utf-8")
    gsc = tmp_path / "data" / "analytics" / "history" / "gsc_by_page.jsonl"
    gsc.parent.mkdir(parents=True)
    gsc.write_text("\n".join(json.dumps(r) for r in [
        {"date": "2026-12-01", "page": "https://navi.omcha.jp/products/b0haaaaaaa/", "impressions": 100, "clicks": 5},
        {"date": "2026-12-02", "page": "https://navi.omcha.jp/products/b0haaaaaaa/", "impressions": 50, "clicks": 1},
        {"date": "2026-10-01", "page": "https://navi.omcha.jp/products/b0haaaaaaa/", "impressions": 999, "clicks": 99},
        {"date": "2026-12-01", "page": "https://navi.omcha.jp/tags/x/", "impressions": 7, "clicks": 7},
        {"date": "2026-12-01", "page": "https://navi.omcha.jp/products/b07bbbbbbb/", "impressions": 10, "clicks": 0},
    ]) + "\nnot json\n", encoding="utf-8")
    return tmp_path


def test_price_band():
    assert t.price_band(2999) == "〜3,000円"
    assert t.price_band(3000) == "3,000〜5,000円"
    assert t.price_band(15000) == "10,000円〜"
    assert t.price_band(None) == t.NO_PRICE
    assert t.price_band(0) == t.NO_PRICE


def test_load_article_attrs(tmp_path):
    root = _repo(tmp_path)
    a = t.load_article_attrs(root, tier_of=lambda b: "S" if b == "タカラトミー" else "D")
    assert a["B0HAAAAAAA"] == {
        "new_character": "新発売 × キャラクター", "character": "キャラクター", "new": "新発売",
        "tier": "tier S", "band": t.NO_PRICE, "stock": "在庫切れ・取扱いなし"}
    assert a["B07BBBBBBB"]["new_character"] == "既存 × それ以外"
    assert a["B07BBBBBBB"]["band"] == "〜3,000円"
    assert a["B07BBBBBBB"]["stock"] == "残りわずか"
    # 互換品はキャラクターにしない・ブランドが空なら「ブランド不明」・価格の観測が無ければ「不明」
    assert a["B0GCCCCCCC"]["character"] == "それ以外"
    assert a["B0GCCCCCCC"]["tier"] == "ブランド不明"
    assert a["B0GCCCCCCC"]["stock"] == "不明"
    only = t.load_article_attrs(root, ["b07bbbbbbb"], tier_of=lambda b: "D")
    assert list(only) == ["B07BBBBBBB"]


def test_gsc_and_ga4_aggregation(tmp_path):
    root = _repo(tmp_path)
    gsc = t.gsc_by_asin(root / "data/analytics/history/gsc_by_page.jsonl", date(2026, 11, 8), date(2026, 12, 5))
    assert gsc == {"B0HAAAAAAA": (150, 6), "B07BBBBBBB": (10, 0)}
    assert t.gsc_by_asin(root / "missing.jsonl", date(2026, 1, 1), date(2026, 12, 31)) == {}
    ga4 = t.ga4_by_asin(
        [{"pagePath": "/products/b0haaaaaaa/", "eventCount": 3}, {"pagePath": "/ranking/", "eventCount": 9}],
        [{"pagePath": "/products/b0haaaaaaa/", "eventName": "page_view", "eventCount": 10},
         {"pagePath": "/products/b0haaaaaaa/", "eventName": "article_feedback", "eventCount": 4}])
    assert ga4 == {"B0HAAAAAAA": (10, 3)}


def test_table_rows_and_top_share(tmp_path):
    root = _repo(tmp_path)
    attrs = t.load_article_attrs(root, tier_of=lambda b: "S" if b == "タカラトミー" else "D")
    clicks = [{"pagePath": "/products/b0haaaaaaa/", "eventCount": 4}]
    events = [{"pagePath": "/products/b0haaaaaaa/", "eventName": "page_view", "eventCount": 8}]
    lines = t.table_article_types(clicks, events, date(2026, 11, 8), date(2026, 12, 5), root, attrs=attrs)
    text = "\n".join(lines)
    assert "**新発売 × キャラクター玩具 (T16 で寄せた型)**" in text
    row = next(l for l in lines if l.startswith("| 新発売 × キャラクター |"))
    cells = [c.strip() for c in row.strip("|").split("|")]
    # 区分 / 記事 / 購入クリックあり / 表示 / 検索クリック / CTR / PV / 購入クリック / 率 / 記事あたり / 上位 5 本
    assert cells == ["新発売 × キャラクター", "1", "100.0%", "150", "6", "4.0%", "8", "4", "50.0%", "4.00", "100.0%"]
    other = next(l for l in lines if l.startswith("| 既存 × それ以外 |"))
    assert other.split("|")[-2].strip() == "—"  # 購入クリック 0 なら割合は出さない
    # 価格帯は安い順、「価格なし」は最後
    band_rows = [l.split("|")[1].strip() for l in lines if l.startswith("| ") and ("円" in l.split("|")[1] or t.NO_PRICE in l.split("|")[1])]
    assert band_rows == ["〜3,000円", t.NO_PRICE]


def test_missing_gsc_warns(tmp_path):
    root = _repo(tmp_path)
    lines = t.table_article_types([], [], date(2026, 11, 8), date(2026, 12, 5), root,
                                  gsc_path=root / "nope.jsonl", attrs={})
    assert any("検索のデータ" in l for l in lines)


def test_format_report_includes_table_j_only_with_repo_root(tmp_path):
    import format_affiliate_click_report as f
    root = _repo(tmp_path)
    meta = {"range": {"start": "2026-11-08", "end": "2026-12-05"}, "fetched_at": "x"}
    clicks = [{"date": "2026-12-01", "pagePath": "/products/b0haaaaaaa/", "eventCount": 2,
               "customEvent:slot": "buy-top", "customEvent:network": "amazon"}]
    assert "### (j)" not in f.build_report(clicks, [], meta)
    assert "### (j) 記事の型ごとの成果" in f.build_report(clicks, [], meta, repo_root=root)


def test_ga4_rows_outside_period_are_dropped():
    clicks = [{"date": "2026-12-01", "pagePath": "/products/b0haaaaaaa/", "eventCount": 2},
              {"date": "2026-10-01", "pagePath": "/products/b0haaaaaaa/", "eventCount": 50}]
    assert t.ga4_by_asin(clicks, [], date(2026, 11, 8), date(2026, 12, 5)) == {"B0HAAAAAAA": (0, 2)}
    assert t.ga4_by_asin(clicks, []) == {"B0HAAAAAAA": (0, 52)}
