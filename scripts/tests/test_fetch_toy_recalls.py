"""fetch_toy_recalls.py: 「候補 0 件」が本当の 0 件か、絞り込みの故障かを見分ける。"""
import json

from scripts import fetch_toy_recalls as ftr


def _row(category, rcl, title):
    return (f'<span class="result_list_category category_1">{category}</span>'
            f'<a href="detail.php?rcl={rcl}&screenkbn=05">{title}</a>'
            f'<span class="result_list_post_date">2026/07/06</span>')


def _run(monkeypatch, tmp_path, html, verified_rcl=None):
    taxonomy = tmp_path / "taxonomy.yaml"
    taxonomy.write_text("brands:\n  - canonical: タカラトミー\n", encoding="utf-8")
    safety = tmp_path / "safety.json"
    entries = [{"url": ftr.DETAIL_BASE.format(rcl=verified_rcl)}] if verified_rcl else []
    safety.write_text(json.dumps({"brand_recalls": {"タカラトミー": entries}}), encoding="utf-8")
    out = tmp_path / "out.json"
    monkeypatch.setattr(ftr, "fetch_listing", lambda _n: html)
    monkeypatch.setattr("sys.argv", ["fetch_toy_recalls.py", "--taxonomy", str(taxonomy),
                                     "--toy-safety", str(safety), "--out", str(out)])
    return ftr.main(), out


def test_brand_match_is_written(monkeypatch, tmp_path):
    rc, out = _run(monkeypatch, tmp_path, _row("文具・娯楽用品", "123", "タカラトミー「おもちゃ」"))
    assert rc == 0
    assert [c["rcl"] for c in json.loads(out.read_text(encoding="utf-8"))["candidates"]] == ["123"]


def test_renamed_category_fails_instead_of_zero_candidates(monkeypatch, tmp_path):
    rc, out = _run(monkeypatch, tmp_path, _row("玩具（新区分）", "123", "タカラトミー「おもちゃ」"))
    assert rc == 1
    assert not out.exists()


def test_zero_candidates_is_ok_when_all_are_verified(monkeypatch, tmp_path):
    rc, out = _run(monkeypatch, tmp_path,
                   _row("文具・娯楽用品", "123", "タカラトミー「おもちゃ」"), verified_rcl="123")
    assert rc == 0
    assert json.loads(out.read_text(encoding="utf-8"))["candidates"] == []
