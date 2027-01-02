"""キーワード台帳 (omcha-ops#97 P0/P1) の検査。

**守りたいのは4つ。**

1. **未測定と SV=0 を混ぜないこと。** `monthly_searches` が空なら未測定であって
   「需要が無い」ではない。ここを取り違えると施策を落とす (実測: `児童 生徒 違い`
   は外部 0 / GSC 1,750 impr)。
2. **表記ゆれを二重に数えないこと。** 「箱根 子連れ」と「箱根子連れ」は別レコードで
   返ってくるので、norm で畳まないと需要が倍に見える。
3. **append-only であること。** 再取得しても当時の数字が消えない。
4. **両サイトが同じ語を primary にしたら見つかること。** これが台帳を共有する理由。
"""
from __future__ import annotations

import datetime
import io
import json
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import kw_ledger as K  # noqa: E402


def _batch(tmp_path, results, block="b", fetched="2026-09-07"):
    p = tmp_path / "batch.json"
    p.write_text(json.dumps({"loc_id": 2392, "language": "ja", "block": block,
                             "fetched": fetched, "results": results},
                            ensure_ascii=False), encoding="utf-8")
    return p


def _run(tmp_path, *argv):
    ext = tmp_path / "external.jsonl"
    asg = tmp_path / "assign.jsonl"
    quota = tmp_path / "quota.jsonl"
    return K.main(["--external", str(ext), "--assign", str(asg),
                  "--quota", str(quota), *argv])


def _rows(tmp_path):
    return K.read_jsonl(tmp_path / "external.jsonl")


def _quota_rows(tmp_path):
    return K.read_jsonl(tmp_path / "quota.jsonl")


def test_months_normalized():
    got = K.months([{"period": "202507", "search_volume": 1900}])
    assert got == [{"month": "2025-07", "volume": 1900}]


def test_measured_flag_separates_zero_from_unmeasured(tmp_path):
    src = _batch(tmp_path, [
        {"keyword": "測れた語", "search_volume": 100, "seo_difficulty": 20,
         "monthly_searches": [{"period": "202608", "search_volume": 100}]},
        # SV=0 かつ monthly_searches が空 = 未測定。sd 17 は機械的に入るだけ。
        {"keyword": "未測定の語", "search_volume": 0, "seo_difficulty": 17,
         "monthly_searches": []},
    ])
    assert _run(tmp_path, "merge", str(src)) == 0
    by_kw = {r["keyword"]: r for r in _rows(tmp_path)}
    assert by_kw["測れた語"]["measured"] is True
    assert by_kw["未測定の語"]["measured"] is False, "SV=0 を「測った結果 0」と読まない"


def test_norm_folds_spacing_variants(tmp_path):
    src = _batch(tmp_path, [
        {"keyword": "箱根 子連れ", "search_volume": 1600,
         "monthly_searches": [{"period": "202608", "search_volume": 1600}]},
        {"keyword": "箱根子連れ", "search_volume": 1600,
         "monthly_searches": [{"period": "202608", "search_volume": 1600}]},
    ])
    _run(tmp_path, "merge", str(src))
    rows = _rows(tmp_path)
    assert len(rows) == 1, "2件目は同じ norm なので skip される (足すと二重に数える)"
    assert K.normalize_key("箱根 子連れ") == K.normalize_key("箱根子連れ")


def test_merge_is_append_only(tmp_path):
    src = _batch(tmp_path, [{"keyword": "語", "search_volume": 100,
                             "monthly_searches": [{"period": "202608",
                                                   "search_volume": 100}]}],
                 fetched="2026-06-01")
    _run(tmp_path, "merge", str(src))
    src2 = _batch(tmp_path, [{"keyword": "語", "search_volume": 250,
                              "monthly_searches": [{"period": "202609",
                                                    "search_volume": 250}]}],
                  fetched="2026-09-07")
    _run(tmp_path, "merge", str(src2), "--refresh")

    rows = _rows(tmp_path)
    assert len(rows) == 2, "再取得は追記。当時の数字を消さない"
    cur = K.latest(rows)
    assert cur[("語", 2392, "ja")]["sv"] == 250, "最新は fetched_at が大きい方"
    assert any(r["sv"] == 100 for r in rows), "古い行が残っている"


def test_merge_skips_known_word_without_refresh(tmp_path):
    src = _batch(tmp_path, [{"keyword": "語", "search_volume": 100,
                             "monthly_searches": []}])
    _run(tmp_path, "merge", str(src))
    _run(tmp_path, "merge", str(src))
    assert len(_rows(tmp_path)) == 1


def test_todo_lists_only_unfetched(tmp_path, capsys):
    src = _batch(tmp_path, [{"keyword": "取った語", "search_volume": 10,
                             "monthly_searches": []}])
    _run(tmp_path, "merge", str(src))
    kws = tmp_path / "kw.txt"
    kws.write_text("## ブロック\n取った語\nまだの語\n取った語\n", encoding="utf-8")
    capsys.readouterr()
    _run(tmp_path, "todo", str(kws))
    out = capsys.readouterr().out.splitlines()
    assert out == ["まだの語"]


def test_todo_refresh_stale(tmp_path, capsys):
    src = _batch(tmp_path, [{"keyword": "古い語", "search_volume": 10,
                             "monthly_searches": []}], fetched="2020-01-01")
    _run(tmp_path, "merge", str(src))
    kws = tmp_path / "kw.txt"
    kws.write_text("古い語\n", encoding="utf-8")
    capsys.readouterr()
    _run(tmp_path, "todo", str(kws))
    assert capsys.readouterr().out.strip() == "", "既定では再取得しない"
    _run(tmp_path, "todo", str(kws), "--refresh-stale")
    assert capsys.readouterr().out.strip() == "古い語"


def test_import_navi_marks_unknown_measurement(tmp_path):
    src = tmp_path / "ubersuggest_demand.json"
    src.write_text(json.dumps({
        "generated_at": "2026-08-10T10:00:25Z",
        "keywords": [
            {"query": "たまごっち", "raw_query": "たまごっち", "volume": 1000000.0,
             "sites": ["www.toysrus.co.jp"], "seo_difficulty": 50.0,
             "suspect_volume": True},
            {"query": "ボリューム無し", "raw_query": "ボリューム無し", "volume": 0.0,
             "sites": ["x.example"], "seo_difficulty": 17.0},
        ]}, ensure_ascii=False), encoding="utf-8")
    _run(tmp_path, "import-navi", "--src", str(src))
    rows = {r["keyword"]: r for r in _rows(tmp_path)}
    assert rows["たまごっち"]["fetched_at"] == "2026-08-10", "CSV の取得日を捏造しない"
    assert rows["たまごっち"]["extra"]["suspect_volume"] is True
    for r in rows.values():
        assert r["measured_unknown"] is True, "CSV 由来は測定の有無を判定していない"
    assert rows["ボリューム無し"]["measured"] is False


def test_import_cache_keeps_block_and_fetched(tmp_path):
    src = tmp_path / "cache.jsonl"
    with io.open(src, "w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps({"keyword": "壬生町おもちゃ博物館", "search_volume": 22200,
                            "seo_difficulty": 24, "loc_id": 2392, "language": "ja",
                            "block": "trip", "fetched": "2026-09-06",
                            "monthly_searches": [{"period": "202507",
                                                  "search_volume": 22200}]},
                           ensure_ascii=False) + "\n")
    _run(tmp_path, "import-cache", "--src", str(src))
    r = _rows(tmp_path)[0]
    assert r["block"] == "trip" and r["fetched_at"] == "2026-09-06"
    assert r["monthly_searches"] == [{"month": "2025-07", "volume": 22200}]
    assert r["source"] == "mcp:keyword_overview"


def test_assign_conflict_is_found(tmp_path, capsys):
    _run(tmp_path, "assign", "箱根 子連れ", "--site", "omcha",
         "--url", "https://omcha.jp/a/")
    _run(tmp_path, "assign", "箱根子連れ", "--site", "navi",
         "--url", "https://navi.omcha.jp/b/")
    capsys.readouterr()
    _run(tmp_path, "report")
    out = capsys.readouterr().out
    assert "衝突 (両サイトが primary) — 1 件" in out, \
        "表記ゆれ違いでも同じ norm なら衝突として出る"


def test_assign_avoid_is_not_a_conflict(tmp_path, capsys):
    _run(tmp_path, "assign", "箱根 子連れ", "--site", "omcha")
    _run(tmp_path, "assign", "箱根 子連れ", "--site", "navi", "--role", "avoid")
    capsys.readouterr()
    _run(tmp_path, "report")
    assert "衝突 (両サイトが primary) — 0 件" in capsys.readouterr().out


def test_assign_latest_decision_wins(tmp_path):
    _run(tmp_path, "assign", "語", "--site", "navi", "--role", "primary",
         "--decided-at", "2026-01-01")
    _run(tmp_path, "assign", "語", "--site", "navi", "--role", "avoid",
         "--decided-at", "2026-09-07")
    cur = K.latest_assign(K.read_jsonl(tmp_path / "assign.jsonl"))
    assert cur[("語", "navi")]["role"] == "avoid"
    assert len(K.read_jsonl(tmp_path / "assign.jsonl")) == 2, "判断の履歴も残す"


def test_report_flags_stale_only_for_assigned_words(tmp_path, capsys):
    src = _batch(tmp_path, [
        {"keyword": "採用した語", "search_volume": 10, "monthly_searches": []},
        {"keyword": "採用していない語", "search_volume": 10, "monthly_searches": []},
    ], fetched="2020-01-01")
    _run(tmp_path, "merge", str(src))
    _run(tmp_path, "assign", "採用した語", "--site", "omcha")
    capsys.readouterr()
    _run(tmp_path, "report")
    out = capsys.readouterr().out
    assert "外部データが古い — 1 件" in out, "全件ではなく採否を分けた語だけを見る"
    assert "採用していない語" not in out.split("## 未測定")[0]


def test_report_lists_unmeasured_with_a_warning(tmp_path, capsys):
    src = _batch(tmp_path, [{"keyword": "未測定の語", "search_volume": 0,
                             "monthly_searches": []}])
    _run(tmp_path, "merge", str(src))
    capsys.readouterr()
    _run(tmp_path, "report")
    out = capsys.readouterr().out
    assert "未測定 (monthly_searches が空) — 1 語" in out
    assert "需要が無いという意味ではない" in out


def test_stats_runs_on_empty_ledger(tmp_path, capsys):
    _run(tmp_path, "stats")
    assert "external.jsonl: 0 行" in capsys.readouterr().out


def test_unknown_site_is_rejected(tmp_path):
    with pytest.raises(SystemExit):
        _run(tmp_path, "assign", "語", "--site", "wordpress")


def _ledger_with_csv(tmp_path, rows):
    src = tmp_path / "ubersuggest_demand.json"
    src.write_text(json.dumps({"generated_at": "2026-08-10T00:00:00Z",
                               "keywords": rows}, ensure_ascii=False),
                   encoding="utf-8")
    _run(tmp_path, "import-navi", "--src", str(src))


def test_refetch_queue_orders_and_excludes(tmp_path, capsys):
    """1 日 100 レポートしか引けないので、枠の使い道が成果を決める。"""
    _ledger_with_csv(tmp_path, [
        {"query": "大きい語", "raw_query": "大きい語", "volume": 5000.0},
        {"query": "小さい語", "raw_query": "小さい語", "volume": 10.0},
        # CSV の集計崩れ。測り直す対象ではなく CSV 側が壊れている印
        {"query": "崩れた語", "raw_query": "崩れた語", "volume": 1000000.0,
         "suspect_volume": True},
        # WP が上位で取っている語。navi では使えないので枠を使わない
        {"query": "WPの語", "raw_query": "WPの語", "volume": 9000.0},
    ])
    wp = tmp_path / "wp_demand.jsonl"
    with io.open(wp, "w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps({"kind": "wp_query_window", "date": "2026-08-30"}) + "\n")
        f.write(json.dumps({"query": "WPの語", "norm": K.normalize_key("WPの語"),
                            "clicks": 400.0, "impressions": 5000.0,
                            "position": 1.4}, ensure_ascii=False) + "\n")

    capsys.readouterr()
    _run(tmp_path, "refetch-queue", "--limit", "10", "--wp-demand", str(wp))
    cap = capsys.readouterr()
    assert cap.out.splitlines() == ["大きい語", "小さい語"], \
        "suspect と WP 既得を外し、CSV volume の降順で出す"
    assert "suspect=1" in cap.err and "wp既得=1" in cap.err, "除外の根拠を出す"


def test_refetch_queue_respects_daily_limit(tmp_path, capsys):
    _ledger_with_csv(tmp_path, [
        {"query": "語%d" % i, "raw_query": "語%d" % i, "volume": float(100 - i)}
        for i in range(5)])
    capsys.readouterr()
    _run(tmp_path, "refetch-queue", "--limit", "2", "--wp-demand", "")
    cap = capsys.readouterr()
    assert cap.out.splitlines() == ["語0", "語1"]
    assert "残り 3" in cap.err


def test_refetch_queue_skips_already_measured(tmp_path, capsys):
    """MCP で測り直した語は二度と queue に出ない (measured_unknown が消えるため)。"""
    _ledger_with_csv(tmp_path, [{"query": "語", "raw_query": "語", "volume": 100.0}])
    src = _batch(tmp_path, [{"keyword": "語", "search_volume": 40,
                             "monthly_searches": [{"period": "202608",
                                                   "search_volume": 40}]}],
                 fetched="2026-09-07")
    _run(tmp_path, "merge", str(src), "--refresh")
    capsys.readouterr()
    _run(tmp_path, "refetch-queue", "--wp-demand", "")
    assert capsys.readouterr().out.strip() == ""


def test_refetch_queue_puts_spelling_variants_last(tmp_path, capsys):
    """表記揺れ (の・空白・長音・語順) は 8 割が同じ値を返すだけなので、裾の最後に回す。"""
    _ledger_with_csv(tmp_path, [
        {"query": "トミカ バケツ", "raw_query": "トミカ バケツ", "volume": 2400.0},
        {"query": "トミカのバケツ", "raw_query": "トミカのバケツ", "volume": 1900.0},
        {"query": "ハイエース トミカ", "raw_query": "ハイエース トミカ", "volume": 1900.0},
        {"query": "ハロウィーン絵本", "raw_query": "ハロウィーン絵本", "volume": 1600.0},
        {"query": "別の語", "raw_query": "別の語", "volume": 100.0},
    ])
    # 実測済みの語の揺れも後回し
    src = _batch(tmp_path, [
        {"keyword": "トミカ ハイエース", "search_volume": 1900,
         "monthly_searches": [{"period": "202609", "search_volume": 1900}]},
        {"keyword": "ハロウィン 絵本", "search_volume": 1900,
         "monthly_searches": [{"period": "202609", "search_volume": 1900}]},
    ], fetched="2026-10-05")
    _run(tmp_path, "merge", str(src))
    capsys.readouterr()
    _run(tmp_path, "refetch-queue", "--wp-demand", "")
    cap = capsys.readouterr()
    assert cap.out.splitlines() == [
        "トミカ バケツ", "別の語", "トミカのバケツ", "ハイエース トミカ", "ハロウィーン絵本"]
    assert "表記揺れは後回し=3" in cap.err


def test_variant_keys_keep_distinct_words_apart():
    same = lambda a, b: bool(K.variant_keys(a) & K.variant_keys(b))  # noqa: E731
    assert not same("トミカ 消防署", "トミカ 飛行機")
    assert not same("トミカ 12", "トミカ 21"), "文字単位では並べ替えない"
    assert same("トミカ 12", "12 トミカ")
    assert same("トミカのバケツ", "トミカ バケツ")
    assert same("ハロウィン 絵本", "ハロウィーン絵本")


def test_next_puts_variants_of_reserved_words_last(tmp_path, capsys):
    """同じ日に予約から出す語の揺れを、裾が残り枠で出さない。"""
    _ledger_with_csv(tmp_path, [
        {"query": "ハイエース トミカ", "raw_query": "ハイエース トミカ", "volume": 1900.0},
        {"query": "別の語", "raw_query": "別の語", "volume": 100.0},
    ])
    q = tmp_path / "queue.d"
    q.mkdir()
    (q / "010-x.txt").write_text("# 予約\nトミカ ハイエース\n", encoding="utf-8")
    capsys.readouterr()
    _run(tmp_path, "next", "--limit", "2", "--queue-dir", str(q), "--wp-demand", "",
         "--include-tail")
    assert capsys.readouterr().out.splitlines() == ["トミカ ハイエース", "別の語"]


def test_quota_date_uses_utc_not_jst_clock():
    """00:00 UTC = 09:00 JST でリセットされるので、UTC暦日がそのまま境界になる。

    JST 03:00 (=前日 18:00 UTC) はまだリセット前なので前日ぶんの枠として
    扱われないといけない。UTC の暦日を使えばこれが自動的に成り立つ。
    """
    before_reset_utc = datetime.datetime(2026, 9, 12, 18, 0,
                                         tzinfo=datetime.timezone.utc)
    assert K.quota_date(before_reset_utc) == "2026-09-12"
    after_reset_utc = datetime.datetime(2026, 9, 13, 0, 30,
                                        tzinfo=datetime.timezone.utc)
    assert K.quota_date(after_reset_utc) == "2026-09-13"


def test_merge_records_actual_result_count_not_added_count(tmp_path):
    """枠を消費したのは `results` の件数。skip された語も MCP は呼んでいる。"""
    src = _batch(tmp_path, [
        {"keyword": "新しい語", "search_volume": 10, "monthly_searches": []},
        {"keyword": "新しい語", "search_volume": 10, "monthly_searches": []},
    ])
    _run(tmp_path, "merge", str(src), "--origin", "queue")
    rows = _quota_rows(tmp_path)
    assert len(rows) == 1
    assert rows[0]["event"] == "merge"
    assert rows[0]["origin"] == "queue"
    assert rows[0]["count"] == 2, "2件目は台帳には足されない (skip) が枠は2件消費している"
    assert rows[0]["date"] == K.quota_date()


def test_merge_without_results_does_not_record_quota(tmp_path):
    src = _batch(tmp_path, [])
    _run(tmp_path, "merge", str(src))
    assert _quota_rows(tmp_path) == []


def test_quota_status_reports_remaining(tmp_path, capsys):
    today = K.quota_date()
    src = _batch(tmp_path, [{"keyword": "語%d" % i, "search_volume": 1,
                             "monthly_searches": []} for i in range(30)])
    _run(tmp_path, "merge", str(src), "--origin", "tail")
    capsys.readouterr()
    _run(tmp_path, "quota-status")
    out = capsys.readouterr().out
    assert today in out
    assert "使用 30/100" in out
    assert "残り 70" in out
    assert "tail=30" in out
    assert "枯渇: いいえ" in out


def test_quota_exhausted_is_flagged_in_status(tmp_path, capsys):
    _run(tmp_path, "quota-exhausted", "--date", "2026-09-09")
    capsys.readouterr()
    _run(tmp_path, "quota-status", "--date", "2026-09-09")
    assert "枯渇: はい" in capsys.readouterr().out


def test_quota_status_shows_zero_remaining_when_exhausted(tmp_path, capsys):
    """403 で失敗した呼び出しは results に入らず used に数えられない。

    `limit - used` だけで残数を出すと、実際には枠が無いのに「残り 70」の
    ように残数があるかのような数字になる (omcha-ops#182 指摘3)。
    """
    src = _batch(tmp_path, [{"keyword": "語%d" % i, "search_volume": 1,
                             "monthly_searches": []} for i in range(30)])
    _run(tmp_path, "merge", str(src), "--origin", "tail")
    _run(tmp_path, "quota-exhausted")
    capsys.readouterr()
    _run(tmp_path, "quota-status")
    out = capsys.readouterr().out
    assert "使用 30/100" in out, "内訳の実数は残す"
    assert "残り 0" in out
    assert "枯渇: はい" in out


def test_merge_does_not_double_count_when_rerun_on_same_batch(tmp_path):
    """同じ batch.json をエラー後にやり直しても枠を二重計上しない (omcha-ops#182 指摘5)。"""
    src = _batch(tmp_path, [{"keyword": "語%d" % i, "search_volume": 1,
                             "monthly_searches": []} for i in range(30)])
    _run(tmp_path, "merge", str(src), "--origin", "tail")
    _run(tmp_path, "merge", str(src), "--origin", "tail")
    rows = _quota_rows(tmp_path)
    assert len(rows) == 1, "同一内容の batch を2回 merge しても quota は1行だけ"
    assert rows[0]["count"] == 30

    # 内容が違う batch (同じ語でも fetched が違う = 別の実行) は別計上でよい
    src2 = _batch(tmp_path, [{"keyword": "語%d" % i, "search_volume": 1,
                              "monthly_searches": []} for i in range(30)],
                  fetched="2026-09-10")
    _run(tmp_path, "merge", str(src2), "--origin", "tail", "--refresh")
    assert len(_quota_rows(tmp_path)) == 2, "内容が違えば別 batch として計上する"


def test_quota_report_shows_zero_for_untouched_days(tmp_path, capsys):
    src = _batch(tmp_path, [{"keyword": "語", "search_volume": 1,
                             "monthly_searches": []}])
    _run(tmp_path, "merge", str(src), "--origin", "queue")
    capsys.readouterr()
    _run(tmp_path, "quota-report", "--days", "3", "--end-date", K.quota_date())
    out = capsys.readouterr().out
    assert "used=  1/100" in out
    assert out.count("used=  0/100") == 2, \
        "触っていない日も「0件」として出る (未記録とは区別しつつ0扱い)"


def test_refetch_queue_keep_list(tmp_path, capsys):
    """枠は「navi が実際に使う語」に割り当てる (5,292語=53日 → 158語=2日)。"""
    _ledger_with_csv(tmp_path, [
        {"query": "使う語", "raw_query": "使う語", "volume": 100.0},
        {"query": "使わない語", "raw_query": "使わない語", "volume": 9999.0},
        {"query": "元クエリ側で一致", "raw_query": "元クエリ側で一致", "volume": 50.0},
    ])
    keep = tmp_path / "demand_keywords.json"
    keep.write_text(json.dumps({"keywords": [
        {"keyword": "使う語", "source_queries": []},
        {"keyword": "別の語", "source_queries": ["元クエリ 側で一致"]},
    ]}, ensure_ascii=False), encoding="utf-8")

    capsys.readouterr()
    _run(tmp_path, "refetch-queue", "--wp-demand", "", "--keep-list", str(keep))
    cap = capsys.readouterr()
    assert cap.out.splitlines() == ["使う語", "元クエリ側で一致"], \
        "source_queries 側の表記ゆれでも norm が一致すれば残る"
    assert "リスト外=1" in cap.err


def test_next_does_not_fill_with_tail_by_default(tmp_path, capsys):
    """裾は既定で出さない。予約が少ない日は枠が余る。"""
    _ledger_with_csv(tmp_path, [{"query": "裾の語", "raw_query": "裾の語", "volume": 100.0}])
    q = tmp_path / "queue.d"
    q.mkdir()
    (q / "010-x.txt").write_text("# 予約\n新しい語\n", encoding="utf-8")
    capsys.readouterr()
    _run(tmp_path, "next", "--limit", "5", "--queue-dir", str(q), "--wp-demand", "")
    cap = capsys.readouterr()
    assert cap.out.splitlines() == ["新しい語"]
    assert "枠が 4 語あまる" in cap.err


def test_next_include_tail_fills_the_rest(tmp_path, capsys):
    _ledger_with_csv(tmp_path, [{"query": "裾の語", "raw_query": "裾の語", "volume": 100.0}])
    q = tmp_path / "queue.d"
    q.mkdir()
    (q / "010-x.txt").write_text("# 予約\n新しい語\n", encoding="utf-8")
    capsys.readouterr()
    _run(tmp_path, "next", "--limit", "5", "--queue-dir", str(q), "--wp-demand", "",
         "--include-tail")
    assert capsys.readouterr().out.splitlines() == ["新しい語", "裾の語"]


def test_refetch_queue_still_available_explicitly(tmp_path, capsys):
    _ledger_with_csv(tmp_path, [{"query": "裾の語", "raw_query": "裾の語", "volume": 100.0}])
    capsys.readouterr()
    _run(tmp_path, "refetch-queue", "--limit", "5", "--wp-demand", "")
    assert capsys.readouterr().out.splitlines() == ["裾の語"]


# --- next: 選別で no_data の語を一定期間出さない (omcha-ops#999) ---------------


def _screen(tmp_path, rows):
    p = tmp_path / "screen.jsonl"
    p.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
                 encoding="utf-8")
    return p


def _next_out(tmp_path, capsys, screen, *extra):
    q = tmp_path / "queue.d"
    q.mkdir(exist_ok=True)
    capsys.readouterr()
    _run(tmp_path, "next", "--queue-dir", str(q), "--wp-demand", "",
         "--include-tail", "--screen", str(screen), *extra)
    return capsys.readouterr().out.splitlines()


def _days_ago(n):
    return (datetime.date.today() - datetime.timedelta(days=n)).isoformat()


def test_next_skips_recent_no_data_words(tmp_path, capsys):
    _ledger_with_csv(tmp_path, [
        {"query": "データ無し語", "raw_query": "データ無し語", "volume": 100.0},
        {"query": "普通の語", "raw_query": "普通の語", "volume": 100.0},
    ])
    q = tmp_path / "queue.d"
    q.mkdir()
    (q / "010-x.txt").write_text("# 予約\n予約のデータ無し\n予約の普通\n", encoding="utf-8")
    screen = _screen(tmp_path, [
        {"keyword": "データ無し語", "norm": K.normalize_key("データ無し語"),
         "sv": 0, "state": "no_data", "screened_at": _days_ago(10)},
        {"keyword": "予約のデータ無し", "norm": K.normalize_key("予約のデータ無し"),
         "sv": 0, "state": "no_data", "screened_at": _days_ago(1)},
    ])
    capsys.readouterr()
    _run(tmp_path, "next", "--queue-dir", str(q), "--wp-demand", "",
         "--include-tail", "--screen", str(screen))
    assert capsys.readouterr().out.splitlines() == ["予約の普通", "普通の語"]


def test_next_no_data_expires_at_boundary(tmp_path, capsys):
    """omcha-ops seeds.py と同じ境界: ちょうど 90 日前は期限切れ (出してよい)。"""
    _ledger_with_csv(tmp_path, [
        {"query": "境界の語", "raw_query": "境界の語", "volume": 100.0},
        {"query": "まだの語", "raw_query": "まだの語", "volume": 100.0},
    ])
    screen = _screen(tmp_path, [
        {"keyword": "境界の語", "norm": K.normalize_key("境界の語"),
         "state": "no_data", "screened_at": _days_ago(90)},
        {"keyword": "まだの語", "norm": K.normalize_key("まだの語"),
         "state": "no_data", "screened_at": _days_ago(89)},
    ])
    assert _next_out(tmp_path, capsys, screen) == ["境界の語"]


def test_next_ignores_ok_unknown_and_uses_latest_judgement(tmp_path, capsys):
    _ledger_with_csv(tmp_path, [
        {"query": "okの語", "raw_query": "okの語", "volume": 100.0},
        {"query": "unknownの語", "raw_query": "unknownの語", "volume": 100.0},
        {"query": "後でokの語", "raw_query": "後でokの語", "volume": 100.0},
    ])
    n = K.normalize_key
    screen = _screen(tmp_path, [
        {"keyword": "okの語", "norm": n("okの語"), "state": "ok",
         "screened_at": _days_ago(1)},
        {"keyword": "unknownの語", "norm": n("unknownの語"), "state": "unknown",
         "screened_at": _days_ago(1)},
        {"keyword": "後でokの語", "norm": n("後でokの語"), "state": "no_data",
         "screened_at": _days_ago(20)},
        {"keyword": "後でokの語", "norm": n("後でokの語"), "state": "ok",
         "screened_at": _days_ago(2)},
    ])
    assert sorted(_next_out(tmp_path, capsys, screen)) == sorted(
        ["okの語", "unknownの語", "後でokの語"])


def test_next_without_screen_file_is_unchanged(tmp_path, capsys):
    _ledger_with_csv(tmp_path, [
        {"query": "語", "raw_query": "語", "volume": 100.0}])
    assert _next_out(tmp_path, capsys, tmp_path / "none.jsonl") == ["語"]


# --- next: 窓口で測り終えた語を新記事と種の予約から出さない (omcha-ops#944) ---------


MONTHS = [{"month": "2026-11", "volume": 100}]


def _next_with_desk(tmp_path, capsys, files, desk_rows, *extra):
    q = tmp_path / "queue.d"
    q.mkdir()
    for name, words in files.items():
        (q / name).write_text("# 予約\n" + "\n".join(words) + "\n", encoding="utf-8")
    desk = tmp_path / "desk.jsonl"
    desk.write_text("".join(json.dumps({"norm": K.normalize_key(r["keyword"]), **r},
                                       ensure_ascii=False) + "\n" for r in desk_rows),
                    encoding="utf-8")
    capsys.readouterr()
    _run(tmp_path, "next", "--queue-dir", str(q), "--screen", str(tmp_path / "none.jsonl"),
         "--desk", str(desk), "--screen-api", str(tmp_path / "none.jsonl"), *extra)
    return capsys.readouterr().out.splitlines()


def test_next_skips_newpost_and_seed_words_measured_by_desk(tmp_path, capsys):
    """月ごとの数まである語だけを外す。幅だけ・数字なしの語は測る。"""
    out = _next_with_desk(
        tmp_path, capsys,
        {"001-newpost-x.txt": ["測った 語", "幅だけ", "数字なし", "月なし", "まだ"],
         "070-seed-2026-12-28.txt": ["種"]},
        [{"keyword": "測った　語", "date": _days_ago(1), "sv": 70, "monthly_searches": MONTHS},
         {"keyword": "種", "date": _days_ago(1), "sv": 70, "monthly_searches": MONTHS},
         {"keyword": "幅だけ", "date": _days_ago(1), "band": [10, 100]},
         {"keyword": "数字なし", "date": _days_ago(1), "sv": None, "band": None},
         {"keyword": "月なし", "date": _days_ago(1), "sv": 50}])
    assert out == ["幅だけ", "数字なし", "月なし", "まだ"]


def test_next_keeps_trip_words_measured_by_desk(tmp_path, capsys):
    """出張の道具は台帳だけを読むので、窓口で測ってあっても出す。"""
    out = _next_with_desk(
        tmp_path, capsys, {"010-s1-x.txt": ["出張"]},
        [{"keyword": "出張", "date": _days_ago(1), "sv": 70, "monthly_searches": MONTHS}])
    assert out == ["出張"]


def test_next_keeps_word_reserved_by_both_newpost_and_trip(tmp_path, capsys):
    out = _next_with_desk(
        tmp_path, capsys, {"001-newpost-x.txt": ["両方"], "010-s1-x.txt": ["両方"]},
        [{"keyword": "両方", "date": _days_ago(1), "sv": 70, "monthly_searches": MONTHS}])
    assert out == ["両方"]


def test_next_desk_only_covers_japan_and_fresh_rows(tmp_path, capsys):
    files = {"001-newpost-x.txt": ["語"]}
    rows = [{"keyword": "語", "date": _days_ago(200), "sv": 70, "monthly_searches": MONTHS}]
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    assert _next_with_desk(tmp_path / "a", capsys, files, rows, "--loc-id", "2840") == ["語"]
    assert _next_with_desk(tmp_path / "b", capsys, files, rows,
                           "--refresh-stale", "--stale-days", "180") == ["語"]


# --- next: 種の選別の API で測り終えた語を種の予約から出さない (omcha-ops#1921) -----


def _api(tmp_path, rows):
    p = tmp_path / "screen_api.jsonl"
    p.write_text("".join(json.dumps({"norm": K.normalize_key(r["keyword"]), **r},
                                    ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    return str(p)


def test_next_skips_seed_words_measured_by_screen_api(tmp_path, capsys):
    """種の予約だけに効く。月ごとの数が無い語と、API の記録に無い語は測る。"""
    day = _days_ago(1)
    api = _api(tmp_path, [
        {"keyword": "測った 種", "screened_at": day, "sv": 70, "monthly_searches": MONTHS},
        {"keyword": "数字なし", "screened_at": day, "sv": 0, "state": "no_data", "monthly_searches": []},
        {"keyword": "新記事", "screened_at": day, "sv": 70, "monthly_searches": MONTHS},
        {"keyword": "出張", "screened_at": day, "sv": 70, "monthly_searches": MONTHS}])
    out = _next_with_desk(
        tmp_path, capsys,
        {"001-newpost-x.txt": ["新記事"], "010-s1-x.txt": ["出張"],
         "070-seed-2026-12-29.txt": ["測った　種", "数字なし", "まだ"]},
        [], "--screen-api", api)
    assert out == ["新記事", "出張", "数字なし", "まだ"]


def test_next_skips_seed_words_measured_in_another_spelling(tmp_path, capsys):
    """種の予約に積まれるのは測った綴り (`measured_as`)。月ごとの数が無ければ測る。"""
    day = _days_ago(1)
    api = _api(tmp_path, [
        {"keyword": "子供 靴", "measured_as": "キッズ 靴", "screened_at": day, "sv": 70,
         "monthly_searches": MONTHS},
        {"keyword": "子供 帽子", "measured_as": "こども 帽子", "screened_at": day, "sv": 0,
         "state": "unknown", "monthly_searches": []}])
    out = _next_with_desk(
        tmp_path, capsys, {"070-seed-x.txt": ["キッズ　靴", "こども 帽子", "こども 靴"]},
        [], "--screen-api", api)
    assert out == ["こども 帽子", "こども 靴"]


def test_next_keeps_seed_word_reserved_elsewhere_after_seed(tmp_path, capsys):
    """種より後ろの名前の予約にもある語は、そちらのために測る。"""
    api = _api(tmp_path, [{"keyword": "両方", "screened_at": _days_ago(1), "sv": 70,
                           "monthly_searches": MONTHS}])
    out = _next_with_desk(
        tmp_path, capsys, {"070-seed-x.txt": ["両方"], "113-s2-x.txt": ["両方"]},
        [], "--screen-api", api)
    assert out == ["両方"]


def test_next_screen_api_only_covers_japan_and_fresh_rows(tmp_path, capsys):
    api = _api(tmp_path, [{"keyword": "語", "screened_at": _days_ago(200), "sv": 70,
                           "monthly_searches": MONTHS}])
    files = {"070-seed-x.txt": ["語"]}
    for name, extra, want in (("a", [], []), ("b", ["--loc-id", "2840"], ["語"]),
                              ("c", ["--refresh-stale", "--stale-days", "180"], ["語"])):
        (tmp_path / name).mkdir()
        assert _next_with_desk(tmp_path / name, capsys, files, [], "--screen-api", api, *extra) == want
