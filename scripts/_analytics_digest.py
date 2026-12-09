"""_analytics_digest.py

A レーン opener 群 (A-1〜A-5 / A-7, epic #1356) の検出を、URL・検索語ごとの
Issue ではなく **週 1 本のまとめ Issue** に束ねるための受け渡し。

## なぜ束ねるか

opener は 1 件の検出ごとに 1 本の Issue を立てていたので、1 回の週次 run で
15〜25 本の Issue が一度に立っていた (2026-12-06 は 25 本)。

- アカウント保護の規律「Issue の一括起票禁止 (1 バースト数件まで・複数項目は
  1 Issue に)」に反する (2026-06-25 のアカウント凍結の再発防止)
- 中身は観測週のスナップショットで、ほとんどが着手されずに期限切れか
  「作業なし」で閉じている。それが Issue 一覧の大半を占め、人が立てた
  優先タスクが埋もれていた

## 仕組み

環境変数 `ANALYTICS_DIGEST` にパスが入っているとき、各 opener の
`create_issue()` は Issue を立てずに (タイトル, 本文) をこのファイルへ 1 行ずつ
積む (`queue_item`)。最後に `open_analytics_digest.py` が積まれたものを
1 本の Issue にまとめて立てる。

各項目の本文は**そのまま**まとめ Issue に入る。だから重複防止マーカー
(`<!-- a2-opp-page:<URL> -->` など) もまとめ Issue の本文に残り、従来の仕組みが
変えずに効く:

- 重複判定 (`find_taken_keys`): まとめ Issue が open の間、載っているキーは
  起票しない (以前の「同じ URL の Issue が open なら起票しない」と同じ)
- 期限切れ掃除 (`close_expired_analytics_issues.py`): まとめ Issue の先頭に
  期限マーカーを 1 つ置く。閉じたときは本文の全キーが同じ run の opener へ
  渡る (`_analytics_closed_keys.extract_dedup_keys` は複数キーを拾う)
- 「作業なし」(`wontfix`) で閉じると、載っている全キーが `DISMISS_DAYS` 日
  起票されない。週ごと仕分ける単位がまとめ Issue 1 本になる

環境変数が未設定なら何もしない = 従来どおり 1 件ずつ立てる (手元で opener を
単体実行したときに古いファイルを踏まないよう、既定パスは持たせない)。
"""
from __future__ import annotations

import json
import logging
import os
import pathlib

logger = logging.getLogger("analytics_digest")

ENV_VAR = "ANALYTICS_DIGEST"

# まとめ Issue の本文で項目を区切る目印。A-1 が A-3 の項目だけを読むのに使う
ITEM_SEPARATOR = "<!-- analytics-digest-item -->"


def path_from_env() -> pathlib.Path | None:
    raw = os.environ.get(ENV_VAR, "").strip()
    return pathlib.Path(raw) if raw else None


def queue_item(title: str, body: str, path: pathlib.Path | None = None) -> bool:
    """opener の `create_issue()` から呼ぶ。積めたら True (= Issue は立てない)。"""
    path = path or path_from_env()
    if path is None:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"title": title, "body": body}, ensure_ascii=False) + "\n")
    return True


def read_items(path: pathlib.Path | None = None) -> list[dict]:
    """積まれた項目を積んだ順に返す。無い・読めない行は飛ばす。"""
    path = path or path_from_env()
    if path is None or not path.exists():
        return []
    items: list[dict] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            it = json.loads(line)
        except json.JSONDecodeError:
            logger.warning("skipping a malformed digest line")
            continue
        if isinstance(it, dict) and isinstance(it.get("title"), str) \
                and isinstance(it.get("body"), str):
            items.append(it)
    return items


def split_sections(body: str | None) -> list[str]:
    """Issue 本文を項目ごとに分ける。まとめ Issue でなければ本文 1 つを返す。"""
    body = body or ""
    if ITEM_SEPARATOR not in body:
        return [body]
    return body.split(ITEM_SEPARATOR)[1:]
