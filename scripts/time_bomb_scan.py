"""時計を先へ進めて unit-tests を回し、日付が進むだけで落ちるテストを先に見つける (2026-12-07)。

2026-12-06 16:00 UTC、固定の日付 ("2026-11-23") を使ったテストが本体の期限 (14 日) を
過ぎて落ち、main ごと unit-tests が赤くなって自動 PR 約 30 本が詰まった (#12707)。
同じ型は直後に時計を +30 / +90 日進めて回したら 2 件見つかり、うち 1 件はその日の
12:00 UTC に落ちるところだった (#12729)。コードを読んで探すより、時計を進めて
実際に回すほうが早く確実なので、週 1 回これを回す (67-time-bomb-scan.yml)。

やること:
  1. ずらさずに 1 回回す。落ちたら何もしない (main の赤は 44 の main-red-alert の役目)
  2. OFFSETS の日数ずつ時計を進めて回し、落ちたテストを集める
  3. 結果を --body-out に書き、標準出力の最後の行に failure / success を出す

時計は libfaketime (LD_PRELOAD) で進める。monotonic は進めない
(FAKETIME_DONT_FAKE_MONOTONIC=1。進めると sleep・timeout が狂う)。子プロセスにも
環境変数ごと効く。

既知の限界: 時計で決まらない期限 (外部の証明書・API の応答) は見ない。テストの
中で now を mock しているものは、ずらしても変わらない (それで正しい)。
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from typing import Dict, List, Optional, Sequence

OFFSETS = ("+8d", "+30d", "+90d")  # 週 1 回なので、次の回までに落ちるものを +8d で拾う
FAKETIME_LIB = "/usr/lib/x86_64-linux-gnu/faketime/libfaketime.so.1"
PYTEST = [sys.executable, "-m", "pytest", "scripts/tests", "-q", "-rfE",
          "-p", "no:cacheprovider"]

# parametrize の id は空白を含みうるので、" - " (理由の区切り) の手前までを取る
# 1 回の pytest の上限 (普段は 1〜2 分)。超えたら止まったものとして扱う
RUN_TIMEOUT_S = 600
TIMEOUT_RC = 124

_FAILED_RE = re.compile(r"^(FAILED|ERROR) (.+?)(?: - .*)?$")


def parse_failed(output: str) -> List[str]:
    """pytest -rfE の要約行から、落ちたテストの node id を出た順に重複なく返す。"""
    seen: List[str] = []
    for line in output.splitlines():
        m = _FAILED_RE.match(line)
        if m and m.group(2) not in seen:
            seen.append(m.group(2))
    return seen


def render_body(results: Dict[str, List[str]]) -> str:
    """オフセットごとの落ちたテストから issue の本文を作る (新しく落ちる日が近い順)。"""
    lines = ["時計を先へ進めて unit-tests を回すと落ちるテストがあります。"
             "その日になると main ごと unit-tests が赤くなり、全 PR がマージできなくなります（#12707）。",
             "",
             "| 進めた日数 | 落ちたテスト |",
             "|---|---|"]
    reported: List[str] = []
    for off, failed in results.items():
        new = [t for t in failed if t not in reported]
        reported.extend(new)
        if new:
            lines.append("| {} | {} |".format(off, "<br>".join("`{}`".format(t) for t in new)))
    lines += ["",
              "直し方: テストに書いた固定の日付を、今日からの相対 (`datetime.now() - timedelta(...)`) に"
              "するか、本体へ渡す now を固定する（#12707 / #12729 の直し方）。"
              "実データと今日の日付を比べるテストは required check に置かない。",
              "",
              "手元での再現: `FAKETIME=+30d LD_PRELOAD={} FAKETIME_DONT_FAKE_MONOTONIC=1 "
              "python -m pytest <テスト>`（Linux。apt の libfaketime）".format(FAKETIME_LIB)]
    return "\n".join(lines) + "\n"


def run_pytest(offset: Optional[str]) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    if offset:
        env.update({"FAKETIME": offset, "LD_PRELOAD": FAKETIME_LIB,
                    "FAKETIME_DONT_FAKE_MONOTONIC": "1"})
    # stderr も同じ出力に混ぜる (LD_PRELOAD・起動エラーの理由をログに残す)
    try:
        return subprocess.run(PYTEST, env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, timeout=RUN_TIMEOUT_S)
    except subprocess.TimeoutExpired as e:
        # 止まったことを結果として残す (初回 run 47783594168 は 30 分無出力で打ち切られた)
        out = e.output if isinstance(e.output, str) else (e.output or b"").decode("utf-8", "replace")
        return subprocess.CompletedProcess(PYTEST, TIMEOUT_RC, out + "\n(timed out)\n")


def main(argv: Optional[Sequence[str]] = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--body-out", required=True)
    args = p.parse_args(argv)

    if not os.path.exists(FAKETIME_LIB):
        print("libfaketime not found: " + FAKETIME_LIB, file=sys.stderr)
        return 2

    base = run_pytest(None)
    if base.returncode == TIMEOUT_RC:
        # 時計をずらさずに止まるのは環境の故障。skipped にせず run を赤くする
        print(base.stdout[-3000:])
        print("baseline timed out after {}s".format(RUN_TIMEOUT_S), file=sys.stderr)
        return 3
    if base.returncode != 0:
        # 今の時刻で落ちているなら、それは main の赤 (44 が知らせる)。ここでは判定しない
        print(base.stdout[-3000:])
        print("baseline failed; skipping the scan")
        print("skipped")
        return 0

    results: Dict[str, List[str]] = {}
    for off in OFFSETS:
        res = run_pytest(off)
        failed = parse_failed(res.stdout)
        if res.returncode == TIMEOUT_RC:
            failed = failed + ["(pytest timed out after {}s at {}; see the run log)".format(
                RUN_TIMEOUT_S, off)]
            print(res.stdout[-3000:])
        elif res.returncode != 0 and not failed:
            # 落ちたのにテスト名が取れない (収集エラー等) を「無事」に倒さない
            failed = ["(pytest exit {} at {}; see the run log)".format(res.returncode, off)]
            print(res.stdout[-3000:])
        print("offset {}: {} failed".format(off, len(failed)))
        results[off] = failed

    with open(args.body_out, "w", encoding="utf-8") as f:
        f.write(render_body(results))
    print("failure" if any(results.values()) else "success")
    return 0


if __name__ == "__main__":
    sys.exit(main())
