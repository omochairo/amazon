import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import judge_title_only_decision as jt  # noqa: E402


class FakeResp:
    def __init__(self, status, body=None, text=""):
        self.status_code = status
        self._body = body
        self.text = text

    def json(self):
        return self._body


def ok(p):
    return FakeResp(200, {"answers": {"same_product": {"type": "noul", "noul": p, "confidence": max(p, 1 - p)}},
                          "usage": {"total_input_tokens": 300}})


def _write(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")


@pytest.fixture
def repo(tmp_path):
    raw = tmp_path / "data" / "raw"
    _write(raw / "amazon.json", {"items": [{"asin": "A1", "title": "スクイッシュ"},
                                           {"asin": "A2", "title": "ミュウミュウおすわりぬいぐるみ"}]})
    (tmp_path / "data" / "articles").mkdir(parents=True)
    _write(raw / "per_asin" / "A1" / "youtube.json", {"items": [
        {"title": "スクイッシュで釣果爆上がり #イカメタル", "url": "u1", "_match": "title_only"},
        {"title": "普通の一致", "url": "u2"},
        {"title": "スクイッシュ 開封", "url": "u3", "_match": "title_only_verified"},
    ]})
    _write(raw / "per_asin" / "A1" / "amazon.json", {"item": {"title": "スクイッシュ 正式名"}})
    _write(raw / "per_asin" / "A2" / "youtube.json", {"items": [
        {"title": "ミュウミュウおすわりぬいぐるみ 紹介", "url": "u4", "_match": "title_only"},
    ]})
    return tmp_path


def test_iter_candidates_only_title_only_by_default(repo):
    got = list(jt.iter_candidates(repo / "data" / "raw", ("title_only",)))
    assert [(c["asin"], c["url"]) for c in got] == [("A1", "u1"), ("A2", "u4")]


def test_run_records_and_skips_already_judged(repo, tmp_path):
    out = tmp_path / "out" / "d.jsonl"
    answers = iter([0.03, 0.98])
    calls = []

    def post(url, json, headers, timeout):
        calls.append(json)
        return ok(next(answers))

    s = jt.run(repo, out, "KEY", 10, False, post, sleep=lambda _: None)
    assert s["judged"] == 2 and s["remaining"] == 0
    assert s["title_only"] == {"n": 2, "adopt": 1, "reject": 1}
    rows = [json.loads(l) for l in out.read_text(encoding="utf-8").splitlines()]
    assert rows[0]["amazon_title"] == "スクイッシュ 正式名" and rows[0]["target_title"] == "スクイッシュ"
    payload = json.loads(calls[0]["input"])
    assert payload["video_title"].startswith("スクイッシュで釣果")
    assert calls[0]["model"] == "gemini-decision-1"

    # 2 回目は判定済みを聞かない
    s2 = jt.run(repo, out, "KEY", 10, False, lambda *a, **k: pytest.fail("must not call"), sleep=lambda _: None)
    assert s2["judged"] == 0


def test_does_not_modify_per_asin(repo, tmp_path):
    yt = repo / "data" / "raw" / "per_asin" / "A1" / "youtube.json"
    before = yt.read_text(encoding="utf-8")
    jt.run(repo, tmp_path / "d.jsonl", "KEY", 10, True, lambda *a, **k: ok(0.5), sleep=lambda _: None)
    assert yt.read_text(encoding="utf-8") == before


def test_max_calls_and_include_verified(repo, tmp_path):
    s = jt.run(repo, tmp_path / "d.jsonl", "KEY", 2, True, lambda *a, **k: ok(0.99), sleep=lambda _: None)
    assert s["judged"] == 2 and s["remaining"] == 1


def test_retry_then_error_masks_key():
    seq = iter([FakeResp(429), ok(0.9)])
    res = jt.ask({}, "SECRETKEY", lambda *a, **k: next(seq), sleep=lambda _: None)
    assert res["p_yes"] == 0.9

    with pytest.raises(jt.DecisionError) as e:
        jt.ask({}, "SECRETKEY", lambda *a, **k: FakeResp(400, text="bad SECRETKEY"), sleep=lambda _: None)
    assert "SECRETKEY" not in str(e.value) and "<KEY>" in str(e.value)

    waits = []
    with pytest.raises(jt.DecisionError):
        jt.ask({}, "K", lambda *a, **k: FakeResp(503), sleep=waits.append)
    assert waits == [5, 10, 15]


def test_error_stops_and_keeps_written_rows(repo, tmp_path):
    out = tmp_path / "d.jsonl"
    seq = iter([ok(0.97), FakeResp(403, text="denied")])
    with pytest.raises(jt.DecisionError):
        jt.run(repo, out, "KEY", 10, False, lambda *a, **k: next(seq), sleep=lambda _: None)
    assert len(out.read_text(encoding="utf-8").splitlines()) == 1


def test_load_key_env_then_file(tmp_path, monkeypatch):
    f = tmp_path / "k.env"
    f.write_text("OTHER=1\nGEMINI_API_KEY=\"abc\"\n", encoding="utf-8")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    assert jt.load_key(str(f)) == "abc"
    monkeypatch.setenv("GEMINI_API_KEY", "env")
    assert jt.load_key(str(f)) == "env"
    monkeypatch.delenv("GEMINI_API_KEY")
    with pytest.raises(jt.DecisionError):
        jt.load_key(None)


def test_network_error_retries_then_stops():
    def boom(*a, **k):
        raise ConnectionError("down")
    waits = []
    with pytest.raises(jt.DecisionError) as e:
        jt.ask({}, "K", boom, sleep=waits.append)
    assert waits == [5, 10, 15] and "ConnectionError" in str(e.value)

    seq = iter([FakeResp(502), FakeResp(200, {"answers": {}})])
    with pytest.raises(jt.DecisionError, match="unexpected response"):
        jt.ask({}, "K", lambda *a, **k: next(seq), sleep=lambda _: None)


def test_key_masked_even_across_truncation_boundary():
    key = "K" * 40
    text = "x" * 190 + key
    with pytest.raises(jt.DecisionError) as e:
        jt.ask({}, key, lambda *a, **k: FakeResp(400, text=text), sleep=lambda _: None)
    assert "KKKKK" not in str(e.value)


def test_truncated_last_line_is_not_glued(repo, tmp_path):
    out = tmp_path / "d.jsonl"
    out.write_text('{"asin": "A1", "url": "u1"}\n{"asin": "A2", "ur', encoding="utf-8")
    jt.run(repo, out, "KEY", 10, False, lambda *a, **k: ok(0.99), sleep=lambda _: None)
    rows = [l for l in out.read_text(encoding="utf-8").splitlines()]
    assert json.loads(rows[-1])["url"] == "u4"


def test_duplicate_url_judged_once_and_negative_cap(repo, tmp_path):
    yt = repo / "data" / "raw" / "per_asin" / "A2" / "youtube.json"
    item = {"title": "ミュウミュウ", "url": "u4", "_match": "title_only"}
    _write(yt, {"items": [item, item]})
    calls = []
    s = jt.run(repo, tmp_path / "d.jsonl", "KEY", 10, False,
               lambda *a, **k: calls.append(1) or ok(0.99), sleep=lambda _: None)
    assert len(calls) == 2  # u1 と u4 の 2 件だけ
    s = jt.run(repo, tmp_path / "e.jsonl", "KEY", -1, False,
               lambda *a, **k: pytest.fail("must not call"), sleep=lambda _: None)
    assert s["judged"] == 0


def test_load_key_empty_or_missing_file(tmp_path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    f = tmp_path / "k.env"
    f.write_text("GEMINI_API_KEY=\"\"\n", encoding="utf-8")
    with pytest.raises(jt.DecisionError):
        jt.load_key(str(f))
    with pytest.raises(jt.DecisionError):
        jt.load_key(str(tmp_path / "nope.env"))


def test_main_requires_out():
    with pytest.raises(SystemExit):
        jt.main([])
