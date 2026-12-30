"""遊びの中身を、決まった質問の「はい / いいえ」で読み取って残す (navi-brain#293 案3)。

知育スコアは「書いてある事実の数」だけで決まる (score_calculator.py)。そのうち文章を読まないと
分からない 4 つの事実を、K8 の中の AI (Ollama の gemma4) に読ませ、答えを
``data/raw/per_asin/<ASIN>/play_facts.json`` に残す。**点は付けさせない。**

  split = 別々の遊びが 2 つ以上書いてある       vary = やるたびに結果や中身が変わる
  step  = 難しさの段階か年齢別の使い方がある     end  = 飾る・集める・使い切りが中心

あわせて、ボードゲーム・パズル・フィギュアと、fit_groups.py の 3 つの組 (つなげて遊ぶ・電子・手ざわり) は、
「わが家に合う？」に出す目安 (人数・時間・これだけで遊べるかなど) も読む。これは点に入れない。

**一度読んだ答えは、記事が書き直されるまで読み直さない。** 同じ品を読み直すと 27% で点が動く
(12-27 実測) ので、公開中の点が勝手に動かないようにするため。記事が新しくなったかは ``src``
(記事のファイル名) で見る。誤字の修正など、ファイル名が変わらない直しでは読み直さない。

使い方 (K8・リポジトリの直下で):
  python scripts/play_facts.py fill            # まだ読んでいない記事・書き直された記事を読む
  python scripts/play_facts.py fill --limit 20
  python scripts/play_facts.py check           # 読んでいない記事の数だけを出す (AI は使わない)
記事レーン (writer_lane.py) は、記事の PR を作るときに同じ関数で 1 品ずつ読む。
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import sys
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Iterable

import fit_groups
import toy_type

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
FILE_NAME = "play_facts.json"
VERSION = 1
MODEL = "gemma4:26b-a4b-it-qat"
DEFAULT_OLLAMA_URL = os.environ.get("OLLAMA_HOST") or "http://127.0.0.1:11434"
if "://" not in DEFAULT_OLLAMA_URL:      # Ollama の設定は「host:port」の形でもよい
    DEFAULT_OLLAMA_URL = "http://" + DEFAULT_OLLAMA_URL.replace("0.0.0.0", "127.0.0.1")
PLAY_BATCH, KIND_BATCH, CLASS_BATCH = 8, 6, 7
PLAY_KEYS = ("split", "vary", "step", "end")

# ---------------------------------------------------------------- 決まった形で分かる事実 (AI は使わない)

# それ 1 つで遊べる品か (本体)、足して使う品か。商品名の言葉で見る
_UNIT_NAME = tuple((k, re.compile(p, re.I)) for k, p in (
    ("消耗品", r"(リフィル|詰め?替え|つめかえ|補充用|補充弾|替え芯|替え紙|交換用|スペア|ダーツ\s*\d+\s*(本|発|個)(?!\s*セット)|専用ペン|専用インク|プリント紙|ロール紙|専用シール|感熱紙)"),
    ("付属品", r"(専用\s*(ケース|スタンド|カバー|バッグ|収納|充電|カード|シート|マット|台)|収納ケース|保護フィルム|保護ケース|キャリーケース|アダプタ|充電器|デッキシールド|カードスリーブ|ディスプレイケース|用スタンド|用ケース|用カバー|ドールスタンド|デッキケース|ギアケース|ミニカーケース|たまごっち.*ケース|ペンケース|単品)"),
    ("部品", r"(基礎板(?!付)|直線レール|曲線レール|ターンアウト|複線レール|単線レール|レールキット|追加パーツ|追加レール|拡張(?!機能|現実)|特殊パーツ|ミニパーツ|窓パーツ|ロボット用|エクスパンション|エクステンション|アクセサリーパーツ|パーツセット|アドオン|追加セット|増設|橋脚|ジョイントパーツ|部品)"),
    ("専用ソフト", r"(専用ソフト|ソフトカートリッジ|追加ソフト|対応カートリッジ)"),
))
_UNIT_NEED = re.compile(
    r"([^。\n■●※【]{0,40}(本体(は|が)?[^。\n]{0,10}(別売|必要|含まれ(ません|ていません)|付属(しません|していません))"
    r"|(スターター|基本)セット[^。\n]{0,14}(必要|別売)|単体では(遊べ|使用でき|使え|動き)"
    r"|(本商品|本製品|この商品)(だけ|のみ)では(遊べ|使用でき|使え))[^。\n]{0,30})")
_UNIT_NOT_NEED = re.compile(r"(電池|USB|スマートフォン|スマホ|タブレット)")
_UNIT_BODY = re.compile(r"(本体セット|スターターセット|スターター・セット|本体と|本体付|本体1|本体×1)")
_ONCE = re.compile(r"(シールブック|シールパズル|シール貼り|シールあそび|シール遊び|(?<!水)(?:ぬりえ|塗り絵)|ワークブック|問題集|入浴剤|バスボール|スクラッチ|ペーパークラフト|フレークシール|しーる|シールセット|石けん|花火|ガム\b)")

BODY = "本体"
# 「専用ケース付き」「ダーツ12本付属」は、本体に添えてある物の名前
_ATTACHED = re.compile(r"[^\s、。・/／【】()（）「」+＋&＆]{0,8}?(?<![貼取添送受])付(?:き|属|(?=[\s、。・/／【】()（）「」+＋&＆]|$))")


def unit_of(name: str, features: Iterable[Any]) -> str:
    """それ 1 つで遊べるなら「本体」。足して使う品なら、その種類の名前。"""
    if not _UNIT_BODY.search(name):
        for kind, pattern in _UNIT_NAME:
            if any(not _ATTACHED.match(name, m.end()) for m in pattern.finditer(name)):
                return kind
    m = _UNIT_NEED.search(" ".join(map(str, features)))
    return "本体が別に要る品" if m and not _UNIT_NOT_NEED.search(m.group(0)) else BODY


def is_single_use(name: str) -> bool:
    """シールブック・入浴剤のように、名前から使い切りと分かる品か。"""
    return bool(_ONCE.search(name))


def kind_of(types: Iterable[str]) -> str:
    """「わが家に合う？」の目安を替える 4 つの種類。種類の判定は toy_type.py のものを使う。"""
    t = set(types)
    if "games" in t:
        return "game"
    if "puzzle" in t and "blocks" not in t:
        return "puzzle"
    if "figures" in t and not t & {"pretend", "blocks", "vehicles"}:
        return "figure"
    return "toy"


# ---------------------------------------------------------------- 保存先

def path_of(asin: str, repo_root: pathlib.Path | None = None) -> pathlib.Path:
    return (repo_root or REPO_ROOT) / "data" / "raw" / "per_asin" / asin / FILE_NAME


def load(asin: str, repo_root: pathlib.Path | None = None) -> dict[str, Any] | None:
    """保存した答え。無い・壊れているときは None (点の計算では「何も書かれていない」と同じ扱い)。"""
    if not asin:
        return None
    try:
        data = json.loads(path_of(asin, repo_root).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("play"), dict) else None


def dump(facts: dict[str, Any]) -> str:
    return json.dumps(facts, ensure_ascii=False, sort_keys=True, indent=1) + "\n"


def save(asin: str, facts: dict[str, Any], repo_root: pathlib.Path | None = None) -> pathlib.Path:
    p = path_of(asin, repo_root)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(dump(facts).encode("utf-8"))      # write_text の newline= は Python 3.10 から
    return p


# ---------------------------------------------------------------- 読ませる文

_PLAY_PROMPT = """次のおもちゃそれぞれについて、書いてある文だけを根拠に 4 つの質問へ 1（はい）か 0（いいえ・書いていない）で答えてください。作り手の有名さや宣伝の強さは見ないこと。
別 = 別々の遊びが 2 つ以上、名前か手順で書いてある（例: 神経衰弱とごっこ遊び、積み木と数の計算）。1 つの遊びの言い換え、色・音・形の違い、変形するだけ、持ち運べるだけは 0
変 = やるたびに結果や中身が変わる（組み替えて別の物を作る、対戦や勝ち負けがある、問題・お題が入れ替わる）。同じ動きをくり返すだけは 0
段 = 難しさの段階、または年齢が上がったときの別の使い方が、具体的に書いてある。「長く遊べる」「成長に合わせて」だけは 0
終 = 飾る・集める・一度作って終わり・使い切りが中心（例: 収集用フィギュア、組み立てて飾る模型、シールブック）。くり返し遊べる物は 0
出力は 1 品 1 行で、必ず「番号 別=? 変=? 段=? 終=?」の形にする（? は 0 か 1）。ほかの文字は書かない。
例: 3 別=0 変=1 段=0 終=0
"""

# 種類ごとの目安。(保存する名前, 質問の中の名前, 数を答える項目か)
KIND_FIELDS: dict[str, tuple[tuple[str, str, bool], ...]] = {
    "game": (("people", "人数", True), ("minutes", "時間", True), ("solo", "ひとり", False),
             ("vary", "変", False), ("step", "段", False), ("talk", "話", False)),
    "puzzle": (("pieces", "個数", True), ("step", "段", False), ("other_play", "別", False),
               ("frame", "枠", False), ("again", "再", False)),
    "figure": (("gimmick", "仕掛", False), ("connect", "つなぐ", False), ("extras", "付属", False),
               ("size_cm", "大きさ", True), ("ready", "完成", False), ("blind", "ランダム", False)),
}
_KIND_PROMPT = {
    "game": "人数=遊べる人数（例 2-4。書いていなければ -）／時間=1 回の時間の分（例 15。無ければ -）／ひとり=1 人でも遊べると書いてある 1か0／変=毎回ちがう展開になる 1か0／段=難しさの段階か年齢別のルールがある 1か0／話=会話・協力・表情など人とのやりとりが中心 1か0",
    "puzzle": "個数=ピース数（例 45。無ければ -）／段=難しさの違う物が 2 つ以上入っている・段階がある 1か0／別=絵合わせ以外の遊び（自由に形を作る・ごっこ・数や地図の学び）がある 1か0／枠=枠・台紙・ケースなど片付ける物が付く 1か0／再=何度も組み直して遊べる作り 1か0（作って飾るだけは 0）",
    "figure": "仕掛=動く・光る・音・変形・発射などの仕掛けがある 1か0／つなぐ=同じシリーズの別の品と組み合わせて遊べる 1か0／付属=着替え・武器・小物・台座などが付く 1か0／大きさ=高さか幅の cm（例 15。無ければ -）／完成=組み立てずにすぐ遊べる・飾れる 1か0（書いていなければ -）／ランダム=中身を選べない 1か0",
}


def _join(product: dict[str, Any], key: str) -> str:
    v = product.get(key)
    return " / ".join(map(str, v)) if isinstance(v, list) else ""


def _narrative(article: dict[str, Any], *keys: str) -> str:
    n = article.get("narrative")
    for k in keys if isinstance(n, dict) else ():
        v = n.get(k)
        if v:
            return "".join(map(str, v)) if isinstance(v, list) else str(v)
    return ""


def play_text(article: dict[str, Any]) -> str:
    """4 つの質問に答えさせる文。Amazon の説明は大手ほど短い (中央 87 字 / 無名 477 字) ので短く切り、
    どの記事にも同じ長さである「実際の遊び方」の段落を主に読ませる。"""
    p = article.get("product") or {}
    use = _narrative(article, "daily_use", "story", "why_this_product")
    return (f"{(p.get('name') or '')[:50]}｜特徴: {_join(p, 'features')[:130]}"
            f"｜良い点: {_join(p, 'pros')[:90]}｜遊び方: {use[:260]}")


def kind_text(article: dict[str, Any], item: dict[str, Any] | None) -> str:
    p = article.get("product") or {}
    raw = (item or {}).get("title") or ""
    raw = f"{raw} / {' / '.join(map(str, (item or {}).get('features') or []))}" if item else ""
    specs = json.dumps(article.get("technical_specs"), ensure_ascii=False)
    return re.sub(r"\s+", " ", (
        f"{p.get('name') or ''}｜商品の原文: {raw[:380]}｜仕様: {specs[:200]}｜特徴: {_join(p, 'features')[:200]}"
        f"｜良い点・気になる点: {(_join(p, 'pros') + ' / ' + _join(p, 'cons'))[:200]}"
        f"｜遊び方: {_narrative(article, 'daily_use')[:260]}"))


# ---------------------------------------------------------------- K8 の中の AI に聞く

class ReadError(RuntimeError):
    """AI が応答しない。"""


class _Loop(Exception):
    """AI が同じ文字をくり返して打ち切られた (モデルの状態が崩れると起きる)。"""


def _post(url: str, body: dict[str, Any], timeout: int, tries: int = 3) -> dict[str, Any]:
    last = ""
    for k in range(tries):
        try:
            req = urllib.request.Request(url.rstrip("/") + "/api/generate", json.dumps(body).encode(),
                                         {"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            last = e.read().decode("utf-8", "replace")[:200]
            if "repeat limit" in last:
                raise _Loop(last) from e
        except (OSError, ValueError) as e:
            last = repr(e)[:120]
        if k + 1 < tries:
            time.sleep(10)
    raise ReadError(last)


def ollama(url: str = DEFAULT_OLLAMA_URL, timeout: int = 180) -> Callable[..., str]:
    """プロンプトを渡すと答えの文を返す関数を作る。``schema`` を渡すと、その形の JSON で返る。"""
    def ask(prompt: str, max_tokens: int, schema: dict[str, Any] | None = None) -> str:
        r = _post(url, {"model": MODEL, "stream": False, "think": False, "keep_alive": "10m", "prompt": prompt,
                        **({"format": schema} if schema else {}),
                        "options": {"temperature": 0, "seed": 1, "num_ctx": 8192, "num_predict": max_tokens}},
                  timeout)
        return str(r.get("response") or "")

    def reload() -> None:      # 降ろせば、次の依頼で読み込み直される
        try:
            _post(url, {"model": MODEL, "keep_alive": 0}, 60, tries=1)
            time.sleep(5)
        except (ReadError, _Loop):
            pass
    ask.reload = reload  # type: ignore[attr-defined]
    return ask


def _batched(ask_rows: Callable[[list[str]], dict[int, Any]], rows: list[str], reload: Callable[[], None],
             first: bool = True) -> dict[int, Any]:
    """打ち切られた組は、モデルを読み込み直してもう一度。それでも駄目なら半分に割る (1 品でも駄目なら諦める)。"""
    try:
        return ask_rows(rows)
    except _Loop:
        if first:
            reload()
            return _batched(ask_rows, rows, reload, False)
        if len(rows) == 1:
            return {}
        h = len(rows) // 2
        left = _batched(ask_rows, rows[:h], reload, False)
        right = _batched(ask_rows, rows[h:], reload, False)
        return {**left, **{k + h: v for k, v in right.items()}}


def parse_play(text: str) -> dict[int, dict[str, int]]:
    out: dict[int, dict[str, int]] = {}
    for line in text.splitlines():
        m = re.match(r"\s*(\d+)\D+?別=([01])\s*変=([01])\s*段=([01])\s*終=([01])", line)
        if m:
            out[int(m[1])] = {k: int(m[i + 2]) for i, k in enumerate(PLAY_KEYS)}
    return out


def parse_kind(kind: str, text: str) -> dict[int, dict[str, Any]]:
    """返る形は「変=1」「変1」「1」の 3 通りある。項目名で拾い、名前が無ければ並び順で拾う。"""
    fields = KIND_FIELDS[kind]
    names = [n for _, n, _ in fields]
    out: dict[int, dict[str, Any]] = {}
    for line in text.splitlines():
        m = re.match(r"\s*(\d+)[.．:：]?\s+(.*)", line)
        if not m:
            continue
        s, vals = m[2], []
        for i, n in enumerate(names):
            rest = "|".join(map(re.escape, names[i + 1:]))
            tail = rf"(?=\s+(?:{rest})\s*[=:：]?|$)" if rest else r"$"
            f = re.search(rf"(?:^|\s){n}\s*[=:：]?\s*(.*?)" + tail, s)
            vals.append(f[1].strip(" 。、") if f else None)
        if None in vals:
            parts = s.split()
            if len(parts) != len(names):
                continue
            vals = [re.sub(rf"^{n}=?", "", x).strip("。、") for n, x in zip(names, parts)]
        row: dict[str, Any] = {}
        for (key, _, number), v in zip(fields, vals):
            if number:
                v = re.sub(r"(人|分|ピース|cm|mm)$", "", v or "")
                if re.search(r"\d", v) or v == "何人でも":      # 書いていないものは残さない
                    row[key] = v
            else:
                row[key] = int(v == "1")
        out[int(m[1])] = row
    return out


def read_play(texts: list[str], ask: Callable[..., str]) -> dict[int, dict[str, int]]:
    def rows(q: list[str]) -> dict[int, Any]:
        return parse_play(ask(_PLAY_PROMPT + "\n".join(f"{i}. {t}" for i, t in enumerate(q, 1)), 260))
    return _batched(rows, texts, getattr(ask, "reload", lambda: None))


def read_kind(kind: str, texts: list[str], ask: Callable[..., str]) -> dict[int, dict[str, Any]]:
    names = [n for _, n, _ in KIND_FIELDS[kind]]
    head = ("次の商品それぞれについて、書いてある文だけを根拠に項目を埋めてください。商品知識で補わないこと。書いていなければ - か 0。\n"
            f"項目: {_KIND_PROMPT[kind]}\n出力は 1 品 1 行で、必ず「番号 {' '.join(f'{n}=?' for n in names)}」の形。"
            "ほかの文字は書かない。\n\n")

    def rows(q: list[str]) -> dict[int, Any]:
        return parse_kind(kind, ask(head + "\n".join(f"{i}. {t}" for i, t in enumerate(q, 1)), 320))
    return _batched(rows, texts, getattr(ask, "reload", lambda: None))


def read_classes(texts: list[str], ask: Callable[..., str]) -> dict[int, str]:
    def rows(q: list[str]) -> dict[int, Any]:
        answer = ask(fit_groups.CLASS_PROMPT + "\n".join(f"{i}. {t}" for i, t in enumerate(q, 1)), 120)
        got = fit_groups.parse_class(answer)
        one = re.fullmatch(r"\s*(?:\S{1,3}\s*[=＝:：]\s*)?([A-IZ])\s*", answer) if len(q) == 1 and not got else None
        if one:      # 1 品だけ聞くと「1=D」でなく「D=D」と答える (12-27 実測)
            return {1: one[1]}
        return {i: c for i, c in got.items() if 1 <= i <= len(q)}
    return _batched(rows, texts, getattr(ask, "reload", lambda: None))


def read_link(text: str, ask: Callable[..., str]) -> dict[str, Any] | None:
    """つなげて遊ぶ品の「別に要る物」など。1 品ずつ聞く。読めなければ None (次の回に読む)。
    打ち切られるか答えの形が崩れたら、モデルを読み込み直してもう一度だけ聞く (12-27 実測: 同じ品が 2 回目は読めた)。"""
    for again in (True, False):
        try:
            row = fit_groups.parse(ask(f"{fit_groups.LINK_PROMPT}\n{text}", 500, fit_groups.LINK_SCHEMA))
        except _Loop:
            row = None
        if row is not None:
            return fit_groups.clean_link(row, text)
        if again:
            getattr(ask, "reload", lambda: None)()
    return None


# ---------------------------------------------------------------- 1 品ぶんをまとめる

def rule_facts(article: dict[str, Any], item: dict[str, Any] | None, stem: str) -> dict[str, Any]:
    """AI を使わずに分かる分のうち、保存する物。種類は「どの質問をしたか」の記録として残す。
    部品か・使い切りかは名前の決まりで分かるので保存せず、点を計算するたびに見る (決まりを直せばすぐ点に入る)。"""
    return {"v": VERSION, "src": stem, "kind": kind_of(toy_type.classify_article(article, item or {}))}


def read_many(rows: list[tuple[str, str, dict[str, Any], dict[str, Any] | None]],
              ask: Callable[..., str]) -> dict[str, dict[str, Any]]:
    """(ASIN, 記事のファイル名, 記事, Amazon の商品データ) の列を読み、読めた品だけを返す。"""
    facts = {a: rule_facts(d, item, stem) for a, stem, d, item in rows}
    out: dict[str, dict[str, Any]] = {}
    for i in range(0, len(rows), PLAY_BATCH):
        q = rows[i:i + PLAY_BATCH]
        got = read_play([play_text(d) for _, _, d, _ in q], ask)
        for k, (a, *_rest) in enumerate(q, 1):
            if k in got:
                out[a] = {**facts[a], "play": got[k]}
    for kind in KIND_FIELDS:
        sub = [r for r in rows if r[0] in out and facts[r[0]]["kind"] == kind]
        for i in range(0, len(sub), KIND_BATCH):
            q = sub[i:i + KIND_BATCH]
            got = read_kind(kind, [kind_text(d, item) for _, _, d, item in q], ask)
            for k, (a, *_rest) in enumerate(q, 1):
                if k in got:
                    out[a]["fit"] = got[k]
    try:
        groups = read_groups([r for r in rows if r[0] in out and facts[r[0]]["kind"] == "toy"], ask)
    except ReadError:      # 読み終えた点の事実は捨てない。組は次の回に読む
        groups = {}
    for a, extra in groups.items():
        out[a].update(extra)
    return out


def group_candidates(article: dict[str, Any], item: dict[str, Any] | None) -> list[str]:
    """決まりで当たる 3 つの組 (fit_groups.py)。どれでもない品は空。"""
    p, item = article.get("product") or {}, item or {}
    return fit_groups.candidates(str(p.get("name") or ""), toy_type.browse_node_names(item),
                                 [*(item.get("features") or []), json.dumps(article.get("technical_specs"), ensure_ascii=False)])


def read_groups(rows: list[tuple[str, str, dict[str, Any], dict[str, Any] | None]],
                ask: Callable[..., str]) -> dict[str, dict[str, Any]]:
    """3 つの組に当たる品だけを分ける。つなげて遊ぶ品は目安も読む。{ASIN: {"group": 組, "fit": 目安}}。

    決まりと AI が食い違った品は group を空で残し、もう聞かない。読めなかった品は返さない (次の回に読む)。"""
    cands = {a: group_candidates(d, item) for a, _, d, item in rows}
    todo = [r for r in rows if cands[r[0]]]
    group: dict[str, str] = {}
    for i in range(0, len(todo), CLASS_BATCH):
        q = todo[i:i + CLASS_BATCH]
        got = read_classes([fit_groups.class_text(str((d.get("product") or {}).get("name") or ""),
                                                  toy_type.browse_node_names(item), (item or {}).get("features") or [])
                            for _, _, d, item in q], ask)
        group.update({q[k - 1][0]: fit_groups.agreed(cands[q[k - 1][0]], c) for k, c in got.items()})
    out: dict[str, dict[str, Any]] = {a: {"group": g} for a, g in group.items() if g != "link"}
    for a, _, d, item in todo:
        if group.get(a) == "link":
            fit = read_link(fit_groups.link_text(d, item), ask)
            if fit is not None:
                out[a] = {"group": "link", "fit": fit}
    return out


def _json(path: pathlib.Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def amazon_item(asin: str, repo_root: pathlib.Path | None = None) -> dict[str, Any]:
    d = _json((repo_root or REPO_ROOT) / "data" / "raw" / "per_asin" / asin / "amazon.json")
    return (d.get("item") if isinstance(d, dict) else None) or {}


_STEM = re.compile(r"^\d{4}-\d{2}-\d{2}-([A-Z0-9]{10})$")


def pending(repo_root: pathlib.Path | None = None) -> list[tuple[str, str]]:
    """まだ読んでいない・書き直された記事と、3 つの組をまだ分けていない記事の (ASIN, 記事のファイル名)。
    点を付けない品は除く。"""
    import no_score_items
    root = repo_root or REPO_ROOT
    newest: dict[str, str] = {}
    for f in (root / "data" / "articles").glob("*.json"):
        m = _STEM.match(f.stem)
        if m and f.stem > newest.get(m[1], ""):
            newest[m[1]] = f.stem
    out = []
    for asin, stem in sorted(newest.items()):
        have = load(asin, root) or {}
        if no_score_items.is_no_score(asin):
            continue
        if have.get("src") != stem or needs_group(asin, stem, have, root):
            out.append((asin, stem))
    return out


def needs_group(asin: str, stem: str, have: dict[str, Any], root: pathlib.Path) -> bool:
    """点の事実は読んであるが、3 つの組に当たるかをまだ聞いていない品か。"""
    if have.get("kind") != "toy" or "group" in have:
        return False
    d = _json(root / "data" / "articles" / f"{stem}.json")
    return isinstance(d, dict) and bool(group_candidates(d, amazon_item(asin, root)))


def fill(repo_root: pathlib.Path | None = None, limit: int | None = None, asin: str | None = None,
         ask: Callable[..., str] | None = None, log=print) -> list[str]:
    """読んでいない記事を読んで保存し、書いた ASIN を返す。"""
    root = repo_root or REPO_ROOT
    todo = [t for t in pending(root) if asin in (None, t[0])][:limit]
    ask = ask or ollama()
    done: list[str] = []
    for i in range(0, len(todo), PLAY_BATCH):
        rows = []
        for asin, stem in todo[i:i + PLAY_BATCH]:
            d = _json(root / "data" / "articles" / f"{stem}.json")
            if isinstance(d, dict):
                rows.append((asin, stem, d, amazon_item(asin, root)))
        # 点の事実を読んである品は、点を動かさないように組と目安だけを足す
        have = {a: f for a, stem, _, _ in rows for f in [load(a, root)] if f and f.get("src") == stem}
        for part in ("new", "have"):      # 新しい記事を先に保存する。後の読み取りで止まっても失わない
            if part == "new":
                got = read_many([r for r in rows if r[0] not in have], ask)
            else:
                extra = read_groups([r for r in rows if r[0] in have], ask)
                got = {a: {**have[a], **e} for a, e in extra.items()}
            for a, facts in got.items():
                save(a, facts, root)
                done.append(a)
        log(f"play_facts: {len(done)}/{len(todo)}")
    return done


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cmd", choices=("fill", "check"))
    ap.add_argument("--limit", type=int)
    ap.add_argument("--asin", help="この商品だけを読む (記事レーンが PR を作るときに使う)")
    ap.add_argument("--ollama-url", default=DEFAULT_OLLAMA_URL)
    args = ap.parse_args(argv)
    if args.cmd == "check":
        print(f"play_facts: 読んでいない記事 {len(pending())} 件")
        return 0
    try:
        done = fill(limit=args.limit, asin=args.asin, ask=ollama(args.ollama_url))
    except ReadError as e:
        print(f"play_facts: K8 の AI が応答しません: {e}", file=sys.stderr)
        return 1
    print(f"play_facts: {len(done)} 件を保存")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
