"""scripts/build_page_lastmod.py: content 直下の md の最終コミット時刻 (omcha-ops#1143)。"""
from __future__ import annotations

import importlib.util
import json
import pathlib
import re
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("build_page_lastmod", ROOT / "scripts" / "build_page_lastmod.py")
bpl = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bpl)


def test_parse_takes_newest_commit_and_only_top_level_md():
    log = "\n".join(
        [
            "COMMIT:2026-12-10T10:00:00+09:00",
            "hugo/content/hiragana-toys.md",
            "hugo/content/tags/foo/_index.md",  # 直下でない → 対象外
            "hugo/content/posts/_index.md",
            "",
            "COMMIT:2026-12-03T09:45:57+09:00",
            "hugo/content/hiragana-toys.md",  # 古い方は採らない
            "hugo/content/toys-age-1.md",
            "hugo/layouts/_default/feature.html",  # content 外
            "hugo/content/notes.txt",  # md でない
        ]
    )
    assert bpl.parse_git_log(log) == {
        "hiragana-toys.md": "2026-12-10T10:00:00+09:00",
        "toys-age-1.md": "2026-12-03T09:45:57+09:00",
    }


def test_parse_ignores_paths_before_first_commit_marker():
    assert bpl.parse_git_log("hugo/content/a.md\nCOMMIT:2026-01-01T00:00:00Z\nhugo/content/b.md") == {
        "b.md": "2026-01-01T00:00:00Z"
    }


def _git(repo, *args, env=None):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, env=env)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    r = tmp_path / "r"
    (r / "hugo" / "content" / "tags").mkdir(parents=True)
    _git(r, "init", "-q")
    _git(r, "config", "user.email", "t@example.invalid")
    _git(r, "config", "user.name", "t")
    _git(r, "config", "commit.gpgsign", "false")
    return r


def _commit(repo, msg, when, monkeypatch):
    monkeypatch.setenv("GIT_COMMITTER_DATE", when)
    monkeypatch.setenv("GIT_AUTHOR_DATE", when)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", msg)


def test_main_writes_last_commit_time_per_page(repo, tmp_path, monkeypatch):
    c = repo / "hugo" / "content"
    (c / "feature-a.md").write_text("a1", encoding="utf-8")
    (c / "feature-b.md").write_text("b1", encoding="utf-8")
    (c / "gone.md").write_text("x", encoding="utf-8")
    (c / "tags" / "_index.md").write_text("t", encoding="utf-8")
    _commit(repo, "first", "2026-12-01T10:00:00+09:00", monkeypatch)
    (c / "feature-a.md").write_text("a2", encoding="utf-8")
    (c / "gone.md").unlink()
    _commit(repo, "second", "2026-12-05T10:00:00+09:00", monkeypatch)

    out = tmp_path / "page_lastmod.json"
    assert bpl.main(["--repo", str(repo), "--out", str(out)]) == 0
    data = json.loads(out.read_text(encoding="utf-8"))
    assert set(data) == {"feature-a.md", "feature-b.md"}  # 消したページと tags/ は載らない
    assert data["feature-a.md"].startswith("2026-12-05T10:00:00")
    assert data["feature-b.md"].startswith("2026-12-01T10:00:00")


def _origin_with_analytics_branch(repo, monkeypatch):
    """main に 2 コミットと、親の無い 1 コミットの analytics-data を持つ配布元を作る。"""
    page = repo / "hugo" / "content" / "feature-a.md"
    page.write_text("a1", encoding="utf-8")
    _commit(repo, "first", "2026-12-01T10:00:00+09:00", monkeypatch)
    (repo / "other.txt").write_text("x", encoding="utf-8")
    _commit(repo, "second", "2026-12-05T10:00:00+09:00", monkeypatch)
    _git(repo, "branch", "-M", "main")
    _git(repo, "checkout", "-q", "--orphan", "analytics-data")
    _commit(repo, "snapshot", "2026-12-06T10:00:00+09:00", monkeypatch)
    _git(repo, "checkout", "-q", "main")
    return repo.as_uri()  # file:// でないと --depth が効かない


def _is_shallow(repo):
    return subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--is-shallow-repository"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()


def test_full_clone_with_depth1_fetch_of_other_branch_still_writes(repo, tmp_path, monkeypatch):
    """配信ビルドと同じ手順: フル clone のあと analytics-data だけ --depth 1 で取る。

    リポジトリは shallow 扱いになるが main の履歴は全部あるので、書き出せる。
    """
    url = _origin_with_analytics_branch(repo, monkeypatch)
    clone = tmp_path / "clone"
    _git(tmp_path, "clone", "-q", "--branch", "main", "--single-branch", url, str(clone))
    _git(clone, "fetch", "-q", "--depth", "1", "origin", "analytics-data")
    assert _is_shallow(clone) == "true"  # 不具合の前提が再現できている

    out = tmp_path / "page_lastmod.json"
    assert bpl.main(["--repo", str(clone), "--out", str(out)]) == 0
    data = json.loads(out.read_text(encoding="utf-8"))
    assert set(data) == {"feature-a.md"}
    assert data["feature-a.md"].startswith("2026-12-01T10:00:00")


def test_shallow_clone_of_head_writes_empty(repo, tmp_path, monkeypatch):
    """HEAD 自体が浅いときは全ページが最後の 1 コミットの時刻になるので、書き出さない。"""
    url = _origin_with_analytics_branch(repo, monkeypatch)
    clone = tmp_path / "clone"
    _git(tmp_path, "clone", "-q", "--branch", "main", "--depth", "1", url, str(clone))
    assert _is_shallow(clone) == "true"

    out = tmp_path / "page_lastmod.json"
    assert bpl.main(["--repo", str(clone), "--out", str(out)]) == 0
    assert json.loads(out.read_text(encoding="utf-8")) == {}


def test_main_writes_empty_when_not_a_repo(tmp_path):
    out = tmp_path / "page_lastmod.json"
    assert bpl.main(["--repo", str(tmp_path), "--out", str(out)]) == 0
    assert json.loads(out.read_text(encoding="utf-8")) == {}


def test_sitemap_template_uses_page_lastmod_only_when_lastmod_is_empty():
    """sitemap.xml は .Lastmod が空のときだけ page_lastmod を使う (商品ページの lastmod を上書きしない)。"""
    tpl = (ROOT / "hugo" / "layouts" / "_default" / "sitemap.xml").read_text(encoding="utf-8")
    assert "site.Data.page_lastmod" in tpl
    assert re.search(r"if and \$lastmod\.IsZero \$p\.File", tpl)
    assert "<lastmod>{{ $lastmod.Format" in tpl


def test_gitlab_build_runs_it_before_hugo():
    ci = (ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8")
    i = ci.index("python scripts/build_page_lastmod.py")
    assert i < ci.index("cd hugo && hugo --minify", i)


def test_output_is_gitignored():
    res = subprocess.run(
        ["git", "-C", str(ROOT), "check-ignore", "-q", "hugo/data/page_lastmod.json"], capture_output=True
    )
    assert res.returncode == 0
