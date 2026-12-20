"""scripts/toy_recall_verify_cycle.sh の「処理済み」記録のテスト (#4320 follow-up)。

`gh run download` は成果物が無いときも通信エラーのときも終了コード 1 を返す。
両方を「候補 0 件」とみなして処理済みに記録すると、その月のリコール候補が
照合されないまま飛ばされる。gh / git / python3 を偽物に差し替えて本物の
スクリプトを走らせ、state file に記録される条件を固定する。
"""
from __future__ import annotations

import os
import pathlib
import shutil
import subprocess

import pytest

SCRIPT = pathlib.Path(__file__).resolve().parent.parent / "toy_recall_verify_cycle.sh"
BASH = shutil.which("/bin/bash") or shutil.which("bash")
RUN_ID = "12345"

FAKE_GH = """#!/bin/sh
case "$1 $2" in
  "run list") echo 12345 ;;
  "run download")
    [ "$FAKE_DOWNLOAD" = fail ] && { echo "error fetching artifacts: connection refused" >&2; exit 1; }
    [ "$FAKE_DOWNLOAD" = empty ] && exit 0
    while [ "$1" != "-D" ]; do shift; done
    echo '{}' > "$2/toy_recall_candidates.json" ;;
  "api --paginate")
    [ "$FAKE_LIST" = fail ] && { echo "connection refused" >&2; exit 1; }
    printf '%s' "$FAKE_LIST" ;;
  *) echo "unexpected gh call: $*" >&2; exit 99 ;;
esac
"""

pytestmark = pytest.mark.skipif(BASH is None, reason="bash が無い環境ではスキップ")


def _run(tmp_path, *, listing: str, download: str = "ok", verify_exit: int = 0):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    fakes = {
        "gh": FAKE_GH,
        "git": "#!/bin/sh\nexit 0\n",
        "python3": f'#!/bin/sh\necho "$1" >> "$FAKE_PY_LOG"\nexit {verify_exit}\n',
    }
    for name, body in fakes.items():
        path = bindir / name
        path.write_bytes(body.encode("utf-8"))
        path.chmod(0o755)
    checkout = tmp_path / "checkout"
    (checkout / ".git").mkdir(parents=True)
    state = tmp_path / "state"
    py_log = tmp_path / "py.log"
    env = {
        **os.environ,
        "FAKE_BIN": bindir.as_posix(),
        "FAKE_LIST": listing,
        "FAKE_DOWNLOAD": download,
        "FAKE_PY_LOG": py_log.as_posix(),
        "TOY_RECALL_CHECKOUT_DIR": checkout.as_posix(),
        "TOY_RECALL_STATE_FILE": state.as_posix(),
    }
    # PATH は bash の中で足す (Windows の Git Bash でもパスの形が揃う)
    boot = 'b="$FAKE_BIN"; command -v cygpath >/dev/null && b="$(cygpath -u "$b")"; ' \
           'PATH="$b:$PATH"; export PATH; exec "$BASH" "$0"'
    res = subprocess.run(
        [BASH, "-c", boot, SCRIPT.as_posix()],
        env=env, capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    recorded = state.read_text(encoding="utf-8").strip() if state.exists() else None
    ran = py_log.read_text(encoding="utf-8").split() if py_log.exists() else []
    return res, recorded, ran


def test_missing_artifact_is_marked_processed(tmp_path):
    # 名前の一部だけ一致する別の成果物は「ある」と数えない
    res, recorded, ran = _run(
        tmp_path, listing="toy-recall-candidates-old\n", download="fail")
    assert res.returncode == 0, res.stderr
    assert recorded == RUN_ID
    assert ran == []


@pytest.mark.parametrize("kwargs", [
    {"listing": "fail", "download": "fail"},
    {"listing": "toy-recall-candidates\n", "download": "fail"},
    {"listing": "toy-recall-candidates\n", "download": "empty"},
], ids=["list-fails", "download-fails", "file-missing"])
def test_fetch_failure_is_not_marked_processed(tmp_path, kwargs):
    res, recorded, ran = _run(tmp_path, **kwargs)
    assert res.returncode == 1, res.stderr
    assert "NOT marking processed" in res.stderr
    assert recorded is None
    assert ran == []


def test_verify_failure_is_not_marked_processed(tmp_path):
    res, recorded, _ran = _run(tmp_path, listing="toy-recall-candidates\n", verify_exit=3)
    assert res.returncode == 3, res.stderr
    assert recorded is None


def test_success_verifies_then_marks_processed(tmp_path):
    res, recorded, ran = _run(tmp_path, listing="other\ntoy-recall-candidates\n")
    assert res.returncode == 0, res.stderr
    assert recorded == RUN_ID
    assert ran == ["scripts/verify_toy_recall_matches.py", "scripts/open_toy_recall_issue.py"]
