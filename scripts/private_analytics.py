"""GSC / GA4 の値と検索語を含む出力を、private の置き場と同期する。

amazon は public で、ここにコミットしたものは全世界に公開され、第三者ミラーに残る。
GSC / GA4 の数値・検索語・狙っているキーワードはここに置かない（CLAUDE.md）。
そこで、それらの出力だけを private の navi-brain の ``analytics-data`` ブランチに置き、
使う workflow の中でだけ同じパスへ取り込む。スクリプトは今まで通り
``data/analytics/...`` を読み書きすればよい。

  python3 scripts/private_analytics.py pull                 # 置き場 → 作業ツリー
  python3 scripts/private_analytics.py push -m "message"    # 変えたファイルだけ置き場へ
  python3 scripts/private_analytics.py paths                # 対象のパスを表示

- トークンは環境変数 ``PRIVATE_ANALYTICS_TOKEN``（Actions は secrets.NAVI_BRAIN_DATA_PAT）。
  無ければ ``gh auth token``（K8 の手元）を使う
- push は pull のときの中身（.git/private-analytics.json）と比べて**変わったファイルだけ**送る。
  pull していない作業ツリーからは送らない（古い中身で置き場を巻き戻さないため）
- 同じファイルを別の run が先に書き換えていたら、.jsonl は行を合わせ、
  それ以外はこちらの中身で上書きして警告を出す
- 取得に失敗したら非ゼロで終わる。黙って空のまま続けると、レーンが静かに違う入力で走る

K8 のレーン（Python 3.8）からも import されるので 3.8 で動く書き方にする。
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = "omochairo/amazon-navi-brain"
BRANCH = "analytics-data"

# 置き場に移すパス。"/" で終わるものはディレクトリ（中身を全部）。
# .gitignore にも同じものを書く（tests/test_private_analytics.py が一致を確かめる）。
PRIVATE_PATHS = (
    "data/analytics/gsc_history/",
    "data/analytics/history/gsc_by_page.jsonl",
    "data/analytics/history/gsc_by_query.jsonl",
    "data/analytics/history/gsc_totals.jsonl",
    "data/analytics/history/gsc_wp_by_page.jsonl",
    "data/analytics/history/gsc_wp_by_query.jsonl",
    "data/analytics/history/gsc_wp_totals.jsonl",
    "data/analytics/history/ga4_pages.jsonl",
    "data/analytics/history/ga4_totals.jsonl",
    "data/analytics/query_intent.json",
    "data/analytics/demand_gaps.json",
    "data/analytics/demand_topics.json",
    "data/analytics/demand_supply_probe.json",
    "data/analytics/ubersuggest_demand.json",
    "data/analytics/ubersuggest_llm_judge.json",
    "data/analytics/ubersuggest_product_probe.json",
    "data/analytics/ubersuggest_product_probe_recompute.json",
    "data/analytics/answerability_audit.json",
    "data/demand_keywords.json",
    # 店の売れ筋 (fetch_shop_rankings.py)。どのカテゴリを見ているかも公開しない
    "data/shop_rankings/",
    # 手で回すスクリプトの既定の出力先 (GSC の検索語・サイト全体の表示回数を含む)
    "data/analytics/history/llm_citations.jsonl",
    "docs/multistage-generation-eval/power_analysis.json",
)

MANIFEST_NAME = "private-analytics.json"
BOT_NAME = "github-actions[bot]"
BOT_EMAIL = "41898282+github-actions[bot]@users.noreply.github.com"
PUSH_ATTEMPTS = 5


class SyncError(RuntimeError):
    pass


def _git(args, cwd=None, extra_config=(), check=True):
    cmd = ["git"]
    for c in extra_config:
        cmd += ["-c", c]
    cmd += list(args)
    r = subprocess.run(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       universal_newlines=True, encoding="utf-8")
    if check and r.returncode != 0:
        # トークンは extraheader でしか渡さないので、エラー文に出ない
        raise SyncError("git %s failed: %s" % (args[0], r.stderr.strip()[-500:]))
    return r


def _token():
    tok = os.environ.get("PRIVATE_ANALYTICS_TOKEN", "").strip()
    if tok:
        return tok
    try:
        r = subprocess.run(["gh", "auth", "token"], stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, universal_newlines=True)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    except OSError:
        pass
    raise SyncError("PRIVATE_ANALYTICS_TOKEN が空で、gh auth token も取れない"
                    "（Actions では secrets.NAVI_BRAIN_DATA_PAT を渡す）")


def _remote():
    """(url, git -c の設定) を返す。PRIVATE_ANALYTICS_REMOTE はテスト用のローカルパス。"""
    override = os.environ.get("PRIVATE_ANALYTICS_REMOTE", "").strip()
    if override:
        return override, ()
    basic = base64.b64encode(("x-access-token:%s" % _token()).encode()).decode()
    return ("https://github.com/%s.git" % REPO,
            ("http.https://github.com/.extraheader=AUTHORIZATION: basic %s" % basic,))


def _clone(dest):
    url, cfg = _remote()
    _git(["clone", "--quiet", "--depth", "1", "--single-branch", "--branch", BRANCH,
          url, str(dest)], extra_config=cfg)
    return cfg


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def iter_files(root):
    """root の下にある対象ファイルの相対パス（/ 区切り）を返す。"""
    root = Path(root)
    out = []
    for p in PRIVATE_PATHS:
        if p.endswith("/"):
            d = root / p
            if d.is_dir():
                out += sorted(f.relative_to(root).as_posix()
                              for f in d.rglob("*") if f.is_file())
        elif (root / p).is_file():
            out.append(p)
    return out


def _manifest_path(repo_root):
    r = _git(["rev-parse", "--git-path", MANIFEST_NAME], cwd=repo_root)
    p = Path(r.stdout.strip())
    return p if p.is_absolute() else Path(repo_root) / p


def pull(repo_root="."):
    repo_root = Path(repo_root).resolve()
    tmp = Path(tempfile.mkdtemp(prefix="private-analytics-"))
    try:
        _clone(tmp / "src")
        src = tmp / "src"
        files = iter_files(src)
        # 置き場に無いのに手元に残っているもの (使い回しの作業ツリー) は消す。
        # 残すと次の push で「新しいファイル」と見なされ、置き場で消したものが戻る。
        for rel in sorted(set(iter_files(repo_root)) - set(files)):
            (repo_root / rel).unlink()
        manifest = {}
        for rel in files:
            dest = repo_root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src / rel, dest)
            manifest[rel] = _sha(dest)
        _manifest_path(repo_root).write_text(json.dumps(manifest, indent=1), encoding="utf-8")
        print("private-analytics: pulled %d file(s) from %s@%s" % (len(files), REPO, BRANCH))
        return files
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def merge_jsonl(upstream, ours):
    """先に置き場へ入った行を残し、こちらにだけある行を後ろに足す。"""
    up_lines = upstream.splitlines()
    seen = set(up_lines)
    added = [line for line in ours.splitlines() if line not in seen]
    merged = up_lines + added
    return ("\n".join(merged) + "\n") if merged else ""


def changed_files(repo_root="."):
    repo_root = Path(repo_root).resolve()
    mp = _manifest_path(repo_root)
    if not mp.is_file():
        raise SyncError("pull していない作業ツリーからは push しない"
                        "（古い中身で置き場を巻き戻さないため）。先に pull を実行する")
    manifest = json.loads(mp.read_text(encoding="utf-8"))
    return manifest, [rel for rel in iter_files(repo_root)
                      if manifest.get(rel) != _sha(repo_root / rel)]


def push(repo_root=".", message="data: update private analytics"):
    repo_root = Path(repo_root).resolve()
    manifest, changed = changed_files(repo_root)
    if not changed:
        print("private-analytics: no changes to push")
        return []
    last = None
    for attempt in range(1, PUSH_ATTEMPTS + 1):
        tmp = Path(tempfile.mkdtemp(prefix="private-analytics-"))
        try:
            dst = tmp / "dst"
            cfg = _clone(dst)
            for rel in changed:
                target = dst / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                ours = repo_root / rel
                raced = target.is_file() and _sha(target) != manifest.get(rel)
                if raced and rel.endswith(".jsonl"):
                    target.write_text(merge_jsonl(target.read_text(encoding="utf-8"),
                                                  ours.read_text(encoding="utf-8")),
                                      encoding="utf-8")
                    print("::warning::private-analytics: %s は pull の後に別の run が"
                          "書き換えていたので行を合わせた" % rel)
                else:
                    if raced:
                        print("::warning::private-analytics: %s は pull の後に別の run が"
                              "書き換えていた。こちらの中身で上書きする" % rel)
                    shutil.copyfile(ours, target)
            _git(["add", "--"] + changed, cwd=dst)
            if not _git(["diff", "--cached", "--quiet"], cwd=dst, check=False).returncode:
                print("private-analytics: nothing differs from %s" % BRANCH)
                return []
            _git(["-c", "user.name=%s" % BOT_NAME, "-c", "user.email=%s" % BOT_EMAIL,
                  "commit", "--quiet", "-m", message], cwd=dst)
            r = _git(["push", "--quiet", "origin", "HEAD:%s" % BRANCH], cwd=dst,
                     extra_config=cfg, check=False)
            if r.returncode == 0:
                for rel in changed:
                    manifest[rel] = _sha(repo_root / rel)
                _manifest_path(repo_root).write_text(json.dumps(manifest, indent=1),
                                                     encoding="utf-8")
                print("private-analytics: pushed %d file(s) to %s@%s"
                      % (len(changed), REPO, BRANCH))
                return changed
            err = r.stderr or ""
            last = err.strip()[-300:]
            # 先に別の run が書いた (non-fast-forward) ときだけやり直す。権限などは何度やっても同じ
            if not any(k in err for k in ("rejected", "non-fast-forward", "fetch first",
                                          "cannot lock ref", "remote contains work")):
                break
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        if attempt < PUSH_ATTEMPTS:
            time.sleep(3 * attempt)
    raise SyncError("push に失敗した (%d 回目まで): %s" % (attempt, last))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_pull = sub.add_parser("pull")
    p_pull.add_argument("--repo", default=".")
    p_push = sub.add_parser("push")
    p_push.add_argument("--repo", default=".")
    p_push.add_argument("-m", "--message", default="data: update private analytics")
    sub.add_parser("paths")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "pull":
            pull(a.repo)
        elif a.cmd == "push":
            push(a.repo, a.message)
        else:
            print("\n".join(PRIVATE_PATHS))
    except SyncError as e:
        print("::error::private-analytics: %s" % e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
