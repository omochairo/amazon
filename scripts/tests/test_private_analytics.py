"""scripts/private_analytics.py: private の置き場との同期。

置き場はローカルの bare リポジトリで代用する（PRIVATE_ANALYTICS_REMOTE）。
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import private_analytics as pa  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]


def git(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True).stdout


def _commit_all(cwd, msg):
    git("add", "-A", cwd=cwd)
    git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", msg,
        cwd=cwd)


@pytest.fixture
def store(tmp_path, monkeypatch):
    bare = tmp_path / "store.git"
    git("init", "-q", "--bare", str(bare), cwd=tmp_path)
    seed = tmp_path / "seed"
    git("init", "-q", "-b", pa.BRANCH, str(seed), cwd=tmp_path)
    (seed / "data/analytics/gsc_history").mkdir(parents=True)
    (seed / "data/analytics/gsc_history/2026-W48.json").write_text('{"w": 48}\n')
    (seed / "data/analytics/history").mkdir(parents=True)
    (seed / "data/analytics/history/gsc_by_query.jsonl").write_text('{"d": 1}\n')
    (seed / "data/demand_keywords.json").write_text('{"k": []}\n')
    _commit_all(seed, "seed")
    git("push", "-q", str(bare), "HEAD:%s" % pa.BRANCH, cwd=seed)
    monkeypatch.setenv("PRIVATE_ANALYTICS_REMOTE", str(bare))
    return bare


def _work(tmp_path, name="work"):
    w = tmp_path / name
    git("init", "-q", str(w), cwd=tmp_path)
    return w


def _store_file(bare, tmp_path, rel):
    out = tmp_path / ("peek%d" % len(list(tmp_path.iterdir())))
    git("clone", "-q", "--branch", pa.BRANCH, str(bare), str(out), cwd=tmp_path)
    return (out / rel).read_text()


def test_pull_copies_into_same_paths(store, tmp_path):
    w = _work(tmp_path)
    files = pa.pull(w)
    assert (w / "data/analytics/gsc_history/2026-W48.json").read_text() == '{"w": 48}\n'
    assert (w / "data/demand_keywords.json").is_file()
    assert "data/analytics/history/gsc_by_query.jsonl" in files


def test_push_without_pull_is_refused(store, tmp_path):
    w = _work(tmp_path)
    (w / "data").mkdir()
    (w / "data/demand_keywords.json").write_text("stale\n")
    with pytest.raises(pa.SyncError):
        pa.push(w)


def test_push_sends_only_changed_files(store, tmp_path):
    w = _work(tmp_path)
    pa.pull(w)
    assert pa.push(w) == []
    (w / "data/analytics/gsc_history/2026-W49.json").write_text('{"w": 49}\n')
    assert pa.push(w, "add W49") == ["data/analytics/gsc_history/2026-W49.json"]
    assert _store_file(store, tmp_path, "data/analytics/gsc_history/2026-W49.json") == '{"w": 49}\n'
    # 送った後は manifest が更新され、もう一度送らない
    assert pa.push(w) == []


def test_stale_unchanged_file_does_not_roll_back_store(store, tmp_path):
    a = _work(tmp_path, "a")
    b = _work(tmp_path, "b")
    pa.pull(a)
    pa.pull(b)
    (a / "data/demand_keywords.json").write_text('{"k": ["new"]}\n')
    pa.push(a)
    # b は demand_keywords を触っていないので、古い中身を送り返さない
    (b / "data/analytics/gsc_history/2026-W50.json").write_text("{}\n")
    assert pa.push(b) == ["data/analytics/gsc_history/2026-W50.json"]
    assert _store_file(store, tmp_path, "data/demand_keywords.json") == '{"k": ["new"]}\n'


def test_concurrent_jsonl_appends_are_merged(store, tmp_path):
    a = _work(tmp_path, "a")
    b = _work(tmp_path, "b")
    pa.pull(a)
    pa.pull(b)
    rel = "data/analytics/history/gsc_by_query.jsonl"
    with open(a / rel, "a") as f:
        f.write('{"d": 2}\n')
    pa.push(a)
    with open(b / rel, "a") as f:
        f.write('{"d": 3}\n')
    pa.push(b)
    assert _store_file(store, tmp_path, rel) == '{"d": 1}\n{"d": 2}\n{"d": 3}\n'


def test_merge_jsonl():
    assert pa.merge_jsonl("a\nb\n", "a\nc\n") == "a\nb\nc\n"
    assert pa.merge_jsonl("", "") == ""


def test_missing_store_fails_loudly(tmp_path, monkeypatch):
    monkeypatch.setenv("PRIVATE_ANALYTICS_REMOTE", str(tmp_path / "nope.git"))
    w = _work(tmp_path)
    assert pa.main(["pull", "--repo", str(w)]) == 1


def test_gitignore_lists_every_private_path():
    lines = {line.strip() for line in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()}
    missing = [p for p in pa.PRIVATE_PATHS if "/" + p not in lines]
    assert not missing, "PRIVATE_PATHS を .gitignore にも書く: %s" % missing


def test_private_paths_are_not_tracked():
    tracked = subprocess.run(["git", "ls-files", "--", *pa.PRIVATE_PATHS], cwd=ROOT,
                             capture_output=True, text=True).stdout.split()
    assert not tracked, "public の amazon に GSC/GA4 の出力が残っている: %s" % tracked[:5]


def test_manifest_lives_inside_git_dir(store, tmp_path):
    w = _work(tmp_path)
    pa.pull(w)
    m = json.loads((w / ".git" / pa.MANIFEST_NAME).read_text())
    assert "data/demand_keywords.json" in m


def test_pull_removes_local_files_missing_from_store(store, tmp_path):
    w = _work(tmp_path)
    stale = w / "data/analytics/gsc_history/2020-W01.json"
    stale.parent.mkdir(parents=True)
    stale.write_text("{}\n")
    pa.pull(w)
    assert not stale.exists()
    assert pa.push(w) == []


def test_push_retries_when_another_run_pushed_first(store, tmp_path, monkeypatch):
    a = _work(tmp_path, "a")
    b = _work(tmp_path, "b")
    pa.pull(a)
    pa.pull(b)
    rel = "data/analytics/history/gsc_by_query.jsonl"
    with open(a / rel, "a") as f:
        f.write('{"d": 2}\n')
    with open(b / rel, "a") as f:
        f.write('{"d": 3}\n')
    real_clone = pa._clone
    calls = []

    def racing_clone(dest):
        cfg = real_clone(dest)
        calls.append(dest)
        if len(calls) == 1:  # b が clone した直後に a が先に push する
            pa.push(a)
        return cfg

    monkeypatch.setattr(pa, "_clone", racing_clone)
    monkeypatch.setattr(pa.time, "sleep", lambda s: None)
    assert pa.push(b) == [rel]
    assert _store_file(store, tmp_path, rel) == '{"d": 1}\n{"d": 2}\n{"d": 3}\n'
