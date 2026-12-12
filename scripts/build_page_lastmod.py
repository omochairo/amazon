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

git の履歴が読めない (shallow clone・git が無い) ときは空の {} を書いて正常終了する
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


def git_log(repo: Path, content_rel: str = CONTENT_REL) -> str | None:
    try:
        shallow = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "--is-shallow-repository"],
            capture_output=True, text=True, encoding="utf-8", check=True,
        ).stdout.strip()
        if shallow == "true":
            # 浅い履歴だと全ファイルが最後の 1 コミットの時刻になり、全特集が
            # 「今日変わった」ことになってしまう。出さない方がまし
            print("[page_lastmod] shallow clone なので書き出さない", file=sys.stderr)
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
