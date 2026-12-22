#!/usr/bin/env python3
"""hugo/content 直下の手書きページ (特集・案内) の「本文が変わった日」を書き出す。

出力: hugo/data/page_lastmod.json
  { "hiragana-toys.md": "2026-12-03T09:45:57+09:00", ... }
  キーは content からの相対パス (= Hugo の .File.Path)、値はその md を最後に変えた
  コミットの時刻 (git の %cI)。

なぜ要るか (omcha-ops#1143 の 2026-12-12 のコメント):
  特集ページ (hiragana-toys.md・toys-age-*・xmas-age-* など) は front matter に
  date / lastmod が無く、config.toml で enableGitInfo も切っているので、Hugo の
  .Lastmod が空になり sitemap.xml に <lastmod> が出ていなかった。
  scripts/ci_indexnow.py は lastmod が直近 72 時間以内の URL だけを送るため、
  特集ページは新設しても書き直しても一度も IndexNow で送られなかった
  (Bing Webmaster Tools が /hiragana-toys/ を「IndexNow で送られていない」と指摘)。

なぜ md のコミット時刻か:
  特集ページの HTML は価格・並びが毎日変わるが、それを lastmod にすると全特集が
  毎日送り直しになる (ci_indexnow.py の「毎日数千件を送り直さない」に反する)。
  読み物としての中身 = md 本文が変わった日を lastmod にする。

なぜ enableGitInfo を使わないか:
  GitInfo は content の全ファイル (tags/ brands/ の _index.md 約 5,000 件) に効き、
  list ページの日付が子ページからの集計でなく _index.md のコミット日に変わって
  しまう。ここでは content 直下の md だけを対象にし、sitemap.xml の側も
  「.Lastmod が空のときだけ」この値を使う (商品ページなど既存の lastmod は不変)。

git の履歴が読めない (HEAD の履歴が切れた shallow clone・git が無い) ときは空の {} を書いて正常終了する
(sitemap は従来どおり lastmod 無しになるだけで、ビルドは止めない)。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONTENT_REL = "hugo/content"
OUT_DEFAULT = ROOT / "hugo" / "data" / "page_lastmod.json"
MARK = "COMMIT:"


def parse_git_log(text: str, content_rel: str = CONTENT_REL) -> dict[str, str]:
    """`git log --format=COMMIT:%cI --name-only` の出力から、content 直下の md ごとに
    いちばん新しいコミット時刻を返す (git log は新しい順なので最初に出たものを採る)。"""
    prefix = content_rel.rstrip("/") + "/"
    out: dict[str, str] = {}
    when: str | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith(MARK):
            when = line[len(MARK):].strip()
            continue
        if when is None:
            continue
        path = line.replace("\\", "/")
        if not path.startswith(prefix):
            continue
        rel = path[len(prefix):]
        # 直下の md だけ (posts/ tags/ brands/ などの下は対象外)
        if "/" in rel or not rel.endswith(".md"):
            continue
        out.setdefault(rel, when)
    return out


def head_history_is_truncated(repo: Path) -> bool:
    """HEAD の履歴が浅い clone で途中までしか無いか。

    `git rev-parse --is-shallow-repository` だけでは決めない。これは「リポジトリの
    どこかに浅い境界があるか」なので、フル clone のあとに別ブランチを
    `git fetch --depth 1` しただけでも true になる。配信ビルド (.gitlab-ci.yml の
    build-site) は analytics-data をそう取るため、main の履歴が全部あるのに毎回
    {} を書いていた。境界のコミットが HEAD の履歴の中にあるときだけ「切れている」とする。
    """
    def run(*args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True, text=True, encoding="utf-8", check=True,
        ).stdout

    if run("rev-parse", "--is-shallow-repository").strip() != "true":
        return False
    shallow_file = repo / run("rev-parse", "--git-path", "shallow").strip()
    boundaries = set(shallow_file.read_text(encoding="utf-8").split())
    # 切れた所のコミットは「親の無いコミット」に見えるので、そこだけ突き合わせる
    return not boundaries.isdisjoint(run("rev-list", "--max-parents=0", "HEAD").split())


def git_log(repo: Path, content_rel: str = CONTENT_REL) -> str | None:
    try:
        if head_history_is_truncated(repo):
            # 浅い履歴だと全ファイルが最後の 1 コミットの時刻になり、全特集が
            # 「今日変わった」ことになってしまう。出さない方がまし
            print("[page_lastmod] HEAD の履歴が途中で切れている (shallow clone) ので書き出さない", file=sys.stderr)
            return None
        res = subprocess.run(
            [
                "git", "-C", str(repo), "-c", "core.quotepath=false", "log",
                "--format=" + MARK + "%cI", "--name-only", "--no-renames",
                "--", f":(glob){content_rel}/*.md",
            ],
            capture_output=True, text=True, encoding="utf-8", check=True,
        )
        return res.stdout
    except (OSError, subprocess.CalledProcessError) as e:
        print(f"[page_lastmod] git log を読めない: {e}", file=sys.stderr)
        return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", type=Path, default=ROOT)
    ap.add_argument("--out", type=Path, default=OUT_DEFAULT)
    args = ap.parse_args(argv)

    text = git_log(args.repo)
    data = parse_git_log(text) if text is not None else {}
    # いま無いファイル (消した特集) は載せても害は無いが、読みやすさのため落とす
    content_dir = args.repo / CONTENT_REL
    data = {k: v for k, v in sorted(data.items()) if (content_dir / k).is_file()}

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"[page_lastmod] {len(data)} 件 → {args.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
