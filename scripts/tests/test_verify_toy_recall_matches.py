"""scripts/verify_toy_recall_matches.py unit tests (#4320 follow-up)."""
from __future__ import annotations

import json

from scripts import verify_toy_recall_matches as vtrm


class _FakeCompletedProcess:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def _write_article(tmp_path, filename, asin, name, brand, name_full=""):
    path = tmp_path / filename
    path.write_text(
        json.dumps({"product": {"asin": asin, "name": name, "name_full": name_full or name, "brand": brand}}),
        encoding="utf-8",
    )
    return path


# --------------------------------------------------------------------------
# build_article_index
# --------------------------------------------------------------------------

def test_build_article_index_normalizes_brand_and_skips_no_asin(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _write_article(tmp_path, "a.json", "B0000000AA", "くるくるチャイム", "くもん出版(KUMON)")
    _write_article(tmp_path, "b.json", "B0000000BB", "パズル", "くもん出版")
    (tmp_path / "c.json").write_text(json.dumps({"product": {"name": "ASINなし", "brand": "くもん出版"}}), encoding="utf-8")

    index = vtrm.build_article_index(str(tmp_path / "*.json"))
    assert set(a["asin"] for a in index["くもん出版"]) == {"B0000000AA", "B0000000BB"}


def test_build_article_index_excludes_sidecar_files(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _write_article(tmp_path, "a.json", "B0000000AA", "本体", "レゴ")
    _write_article(tmp_path, "a.quality.json", "B0000000AA", "品質サイドカー", "レゴ")

    index = vtrm.build_article_index(str(tmp_path / "*.json"))
    assert len(index["レゴ"]) == 1


def test_build_article_index_skips_unreadable_json(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "broken.json").write_text("{not json", encoding="utf-8")
    _write_article(tmp_path, "ok.json", "B0000000AA", "本体", "レゴ")

    index = vtrm.build_article_index(str(tmp_path / "*.json"))
    assert list(index.keys()) == ["レゴ"]


# --------------------------------------------------------------------------
# select_relevant_articles — agy への入力サイズを機械的に抑える
# --------------------------------------------------------------------------

def test_select_relevant_articles_passthrough_when_under_limit():
    articles = [{"asin": "A", "name": "x", "name_full": "x"}]
    assert vtrm.select_relevant_articles({"title": "t"}, articles, limit=5) == articles


def test_select_relevant_articles_keeps_true_match_at_top_when_over_limit():
    target = {"asin": "TARGET0001", "name": "くるくるチャイム", "name_full": "くもん出版 くるくるチャイム"}
    noise = [
        {"asin": f"NOISE{i:04d}", "name": f"無関係な知育玩具{i}", "name_full": f"無関係な知育玩具{i} 木製 3歳以上"}
        for i in range(30)
    ]
    candidate = {"title": "くもん出版「玩具：くるくるチャイム」 - 交換／返金"}

    selected = vtrm.select_relevant_articles(candidate, noise + [target], limit=5)
    assert len(selected) == 5
    assert target in selected


def test_select_relevant_articles_falls_back_to_head_when_title_is_empty():
    articles = [{"asin": f"A{i:09d}", "name": "x", "name_full": "x"} for i in range(10)]
    selected = vtrm.select_relevant_articles({"title": ""}, articles, limit=3)
    assert selected == articles[:3]


# --------------------------------------------------------------------------
# parse_verify_response — fail-closed が肝
# --------------------------------------------------------------------------

def test_parse_verify_response_match_found():
    text = "一致: あり\nASIN: B0BD3GW7S8, B0CL4WXQZ6\n理由: 同一商品のセット違い"
    asins, reason = vtrm.parse_verify_response(text, {"B0BD3GW7S8", "B0CL4WXQZ6"})
    assert asins == ["B0BD3GW7S8", "B0CL4WXQZ6"]
    assert reason == "同一商品のセット違い"


def test_parse_verify_response_no_match():
    text = "一致: なし\n理由: 別商品"
    assert vtrm.parse_verify_response(text, {"B0BD3GW7S8"}) == ([], "別商品")


def test_parse_verify_response_rejects_hallucinated_asin():
    """候補一覧に無い ASIN は幻覚とみなし破棄する。"""
    text = "一致: あり\nASIN: B0000000ZZ\n理由: それっぽい"
    asins, _reason = vtrm.parse_verify_response(text, {"B0BD3GW7S8"})
    assert asins == []


def test_parse_verify_response_malformed_falls_back_to_no_match():
    assert vtrm.parse_verify_response("よくわかりません", {"B0BD3GW7S8"}) == ([], "")


def test_parse_verify_response_match_without_asin_line_falls_back_to_no_match():
    text = "一致: あり\n理由: ASIN欄を書き忘れた"
    asins, reason = vtrm.parse_verify_response(text, {"B0BD3GW7S8"})
    assert asins == []
    assert "不正" in reason


def test_parse_verify_response_dedupes_repeated_asin():
    text = "一致: あり\nASIN: B0BD3GW7S8, B0BD3GW7S8\n理由: 重複"
    asins, _reason = vtrm.parse_verify_response(text, {"B0BD3GW7S8"})
    assert asins == ["B0BD3GW7S8"]


# --------------------------------------------------------------------------
# build_agy_argv — #6539 の罠回避形を固定
# --------------------------------------------------------------------------

def test_build_agy_argv_puts_model_before_print():
    argv = vtrm.build_agy_argv("判定して", "gemini-3.8-flash-high")
    assert argv == ["agy", "--model", "gemini-3.8-flash-high", "--print=判定して"]


# --------------------------------------------------------------------------
# call_agy — dbus-run-session フォールバック + 空応答リトライ
# --------------------------------------------------------------------------

def test_call_agy_returns_stdout_on_success(monkeypatch):
    captured = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        return _FakeCompletedProcess(returncode=0, stdout="一致: なし\n理由: 別商品\n")

    monkeypatch.setattr("scripts.verify_toy_recall_matches.subprocess.run", fake_run)
    text = vtrm.call_agy("プロンプト")
    assert text == "一致: なし\n理由: 別商品"
    assert captured["cmd"][:3] == ["dbus-run-session", "--", "agy"]


_MODEL_GONE_STDERR = (
    'error: invalid model selection (--model "gemini-3.8-flash-high" --effort ""): '
    "model gemini-3.8-flash-high is not recognized as a known model or custom model in settings"
)


def test_call_agy_raises_when_model_name_is_gone(monkeypatch):
    """#12461 の再現: モデル名が消えると全候補が即失敗する。リトライせず止める。"""
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return _FakeCompletedProcess(returncode=1, stderr=_MODEL_GONE_STDERR)

    monkeypatch.setattr("scripts.verify_toy_recall_matches.subprocess.run", fake_run)
    try:
        vtrm.call_agy("プロンプト", sleeper=lambda _s: None)
    except vtrm.AgyModelUnavailable as exc:
        assert "agy models" in str(exc)
    else:
        raise AssertionError("AgyModelUnavailable が上がらなかった")
    assert len(calls) == 1


def test_call_agy_other_nonzero_exit_still_skips(monkeypatch):
    def fake_run(cmd, **kwargs):
        return _FakeCompletedProcess(returncode=1, stderr="error: transient")

    monkeypatch.setattr("scripts.verify_toy_recall_matches.subprocess.run", fake_run)
    assert vtrm.call_agy("プロンプト", sleeper=lambda _s: None) == ""


def test_main_exits_nonzero_without_output_when_model_is_gone(monkeypatch, tmp_path):
    _write_article(tmp_path, "a.json", "B000000001", "キャライト", "バンダイ")
    inp = tmp_path / "in.json"
    inp.write_text(json.dumps({"candidates": [
        {"brand": "バンダイ", "title": "バンダイ「玩具：キャライト」 - 返金／回収"},
    ]}, ensure_ascii=False), encoding="utf-8")
    out = tmp_path / "out.json"

    def fake_run(cmd, **kwargs):
        return _FakeCompletedProcess(returncode=1, stderr=_MODEL_GONE_STDERR)

    monkeypatch.setattr("scripts.verify_toy_recall_matches.subprocess.run", fake_run)
    monkeypatch.setattr("scripts.verify_toy_recall_matches.normalize_brand",
                        lambda b: type("N", (), {"canonical": b})())
    monkeypatch.setattr("sys.argv", [
        "verify_toy_recall_matches.py", "--input", str(inp), "--out", str(out),
        "--articles-glob", str(tmp_path / "a.json"),
    ])
    assert vtrm.main() == 3
    assert not out.exists()


def test_call_agy_skips_when_command_not_found(monkeypatch):
    def fake_run(cmd, **kwargs):
        raise FileNotFoundError()

    monkeypatch.setattr("scripts.verify_toy_recall_matches.subprocess.run", fake_run)
    assert vtrm.call_agy("プロンプト") == ""


def test_call_agy_retries_empty_response_then_succeeds(monkeypatch):
    calls = {"n": 0}

    def fake_run(cmd, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return _FakeCompletedProcess(returncode=0, stdout="")
        return _FakeCompletedProcess(returncode=0, stdout="一致: なし\n理由: x")

    monkeypatch.setattr("scripts.verify_toy_recall_matches.subprocess.run", fake_run)
    slept = []
    text = vtrm.call_agy("プロンプト", sleeper=slept.append)
    assert text == "一致: なし\n理由: x"
    assert slept == [vtrm.RETRY_SLEEP_SECONDS]


def test_call_agy_gives_up_after_all_empty(monkeypatch):
    def fake_run(cmd, **kwargs):
        return _FakeCompletedProcess(returncode=0, stdout="")

    monkeypatch.setattr("scripts.verify_toy_recall_matches.subprocess.run", fake_run)
    assert vtrm.call_agy("プロンプト", sleeper=lambda _s: None) == ""


def test_call_agy_retries_timeout_then_succeeds(monkeypatch):
    """mine_experience と異なり timeout もリトライする (見逃し防止、#4320)。"""
    import subprocess

    calls = {"n": 0}

    def fake_run(cmd, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=kwargs.get("timeout", 120))
        return _FakeCompletedProcess(returncode=0, stdout="一致: なし\n理由: x")

    monkeypatch.setattr("scripts.verify_toy_recall_matches.subprocess.run", fake_run)
    slept = []
    assert vtrm.call_agy("プロンプト", sleeper=slept.append) == "一致: なし\n理由: x"
    assert slept == [vtrm.RETRY_SLEEP_SECONDS]


def test_call_agy_gives_up_after_all_timeout(monkeypatch):
    import subprocess

    calls = {"n": 0}

    def fake_run(cmd, **kwargs):
        calls["n"] += 1
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=kwargs.get("timeout", 120))

    monkeypatch.setattr("scripts.verify_toy_recall_matches.subprocess.run", fake_run)
    assert vtrm.call_agy("プロンプト", sleeper=lambda _s: None) == ""
    assert calls["n"] == vtrm.MAX_EXTRA_RETRIES + 1


def test_call_agy_does_not_retry_nonzero_exit(monkeypatch):
    calls = {"n": 0}

    def fake_run(cmd, **kwargs):
        calls["n"] += 1
        return _FakeCompletedProcess(returncode=2, stderr="boom")

    monkeypatch.setattr("scripts.verify_toy_recall_matches.subprocess.run", fake_run)
    assert vtrm.call_agy("プロンプト", sleeper=lambda _s: None) == ""
    assert calls["n"] == 1


# --------------------------------------------------------------------------
# verify_candidates — caller を差し替えて end-to-end 相当を検証
# --------------------------------------------------------------------------

def test_verify_candidates_attaches_matched_asins_from_caller():
    candidates = [
        {"brand": "くもん出版", "title": "くもん出版「玩具：くるくるチャイム」 - 交換／返金", "url": "https://example/1"},
    ]
    index = {
        "くもん出版": [
            {"asin": "B0BD3GW7S8", "name": "くるくるチャイム", "name_full": "くるくるチャイム"},
            {"asin": "B0CL4WXQZ6", "name": "くるくるチャイム＋かさねてコーン20", "name_full": ""},
            {"asin": "B0UNRELATED", "name": "図形キューブ", "name_full": ""},
        ],
    }

    def fake_caller(prompt, *, model, timeout_s):
        assert "B0UNRELATED" in prompt  # 対象ブランドの記事は全部渡している
        return "一致: あり\nASIN: B0BD3GW7S8, B0CL4WXQZ6\n理由: 一次情報と一致"

    out = vtrm.verify_candidates(candidates, index, caller=fake_caller)
    assert out[0]["matched_asins"] == ["B0BD3GW7S8", "B0CL4WXQZ6"]
    assert out[0]["match_reason"] == "一次情報と一致"
    # 入力は破壊しない
    assert "matched_asins" not in candidates[0]


def test_verify_candidates_skips_agy_call_when_brand_has_no_articles():
    calls = []

    def fake_caller(prompt, *, model, timeout_s):
        calls.append(prompt)
        return "一致: あり\nASIN: X\n理由: y"

    out = vtrm.verify_candidates(
        [{"brand": "無名ブランド", "title": "t"}], {}, caller=fake_caller,
    )
    assert out[0]["matched_asins"] == []
    assert out[0]["verify_status"] == vtrm.STATUS_NO_ARTICLES
    assert calls == []


def test_verify_candidates_records_whether_agy_actually_answered():
    """一致なしと agy の故障は matched_asins では区別できない (#8721) — verify_status に残す。"""
    index = {"b": [{"asin": "B0BD3GW7S8", "name": "くるくるチャイム", "name_full": ""}]}
    responses = {
        "answered-none": "一致: なし\n理由: 別商品",
        "answered-match": "一致: あり\nASIN: B0BD3GW7S8\n理由: 同一",
        "failed": "",
        "unparsed": "よく分かりません",
    }
    candidates = [{"brand": "b", "title": key} for key in responses]

    def fake_caller(prompt, *, model, timeout_s):
        return next(v for k, v in responses.items() if k in prompt)

    out = {c["title"]: c for c in vtrm.verify_candidates(candidates, index, caller=fake_caller)}
    assert out["answered-none"]["verify_status"] == vtrm.STATUS_ANSWERED
    assert out["answered-match"]["verify_status"] == vtrm.STATUS_ANSWERED
    assert out["failed"]["verify_status"] == vtrm.STATUS_AGY_FAILED
    assert out["unparsed"]["verify_status"] == vtrm.STATUS_UNPARSED
    assert all(out[k]["matched_asins"] == [] for k in ("answered-none", "failed", "unparsed"))


def test_verify_candidates_match_without_usable_asin_is_not_settled():
    """「一致: あり」なのに ASIN を特定できない答えを「一致なし」で決着させない。

    決着済みにすると open_toy_recall_issue.py が issue を自動 close し、
    リコールの一致を見落とす。
    """
    from scripts import open_toy_recall_issue as otri

    index = {"b": [{"asin": "B0BD3GW7S8", "name": "くるくるチャイム", "name_full": ""}]}
    responses = {
        "no-asin-line": "一致: あり\n理由: ASIN欄を書き忘れた",
        "unknown-asin": "一致: あり\nASIN: B0000000ZZ\n理由: それっぽい",
        "broken-asin": "一致: あり\nASIN: くるくるチャイム\n理由: 商品名で答えた",
        "self-corrected": "一致: なし\n理由: 別商品\n\n一致: あり\nASIN: B0000000ZZ\n理由: 訂正",
    }
    for title, text in responses.items():
        out = vtrm.verify_candidates(
            [{"brand": "b", "title": title}], index,
            caller=lambda prompt, *, model, timeout_s, _t=text: _t,
        )
        assert out[0]["matched_asins"] == [], title
        assert out[0]["verify_status"] == vtrm.STATUS_MATCH_WITHOUT_ASIN, title
        assert otri.unsettled_candidates(out) == out, title


def test_verify_candidates_keeps_answered_when_some_asins_are_valid():
    index = {"b": [{"asin": "B0BD3GW7S8", "name": "くるくるチャイム", "name_full": ""}]}
    out = vtrm.verify_candidates(
        [{"brand": "b", "title": "t"}], index,
        caller=lambda prompt, *, model, timeout_s: "一致: あり\nASIN: B0BD3GW7S8, B0000000ZZ\n理由: x",
    )
    assert out[0]["matched_asins"] == ["B0BD3GW7S8"]
    assert out[0]["verify_status"] == vtrm.STATUS_ANSWERED


def _run_main(monkeypatch, tmp_path, payload, *extra):
    inp, out = tmp_path / "in.json", tmp_path / "out.json"
    inp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr("sys.argv", [
        "verify_toy_recall_matches.py", "--input", str(inp), "--out", str(out), *extra,
    ])
    return vtrm.main(), out


def test_main_zero_candidates_lets_the_next_step_finish(monkeypatch, tmp_path):
    """候補 0 件の月も出力を書く。無いと後段が落ち、同じ run を毎回やり直す。"""
    from scripts import open_toy_recall_issue as otri

    rc, out = _run_main(monkeypatch, tmp_path, {"rows_scanned": 800, "candidates": []})
    assert rc == 0
    assert json.loads(out.read_text(encoding="utf-8")) == {"rows_scanned": 800, "candidates": []}

    def no_gh(*_a, **_k):
        raise AssertionError("候補 0 件で gh を呼んだ")

    monkeypatch.setattr("scripts.open_toy_recall_issue.subprocess.run", no_gh)
    monkeypatch.setattr("sys.argv", [
        "open_toy_recall_issue.py", "--matches", str(out), "--repo", "owner/repo",
    ])
    assert otri.main() == 0


def test_main_rejects_input_without_candidates_list(monkeypatch, tmp_path):
    for payload in ({}, {"candidates": None}):
        rc, out = _run_main(monkeypatch, tmp_path, payload)
        assert rc == 2
        assert not out.exists()


def test_main_does_not_write_when_filter_leaves_nothing(monkeypatch, tmp_path):
    rc, out = _run_main(
        monkeypatch, tmp_path, {"candidates": [{"brand": "b", "title": "t"}]}, "--brand", "無い")
    assert rc == 0
    assert not out.exists()
