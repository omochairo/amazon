"""賞のデータベース (awards.py) と、記事のある商品を突き合わせる (navi-brain#293)。

  python scripts/award_match.py refresh             # 新しい商品・新しい受賞の分だけ確かめる
  python scripts/award_match.py refresh --no-ai     # 番号と名前だけで決まる分だけ

決め方は確かな順に 3 つ。上で決まった賞は、下を見ない。

  1 番号     ISBN・ASIN・JAN が同じ
  2 名前     会社が同じで、会社名を除いた商品名もぴったり同じ
  3 AI       会社が同じで名前が似ている組を、K8 の中の AI (play_facts.py と同じ gemma4) に見せ、
             same = 同じ品 / series = シリーズでの受賞で、この品はその 1 つ / other = 別の品 を選ばせる

旧型と新型、大きさ違い、別のセットは別の品として扱う。3 の答えは ``judged`` に残し、同じ組は二度と聞かない
(聞くたびに印が付いたり消えたりしないように)。まちがいを見つけたら、``judged`` のその組を直せば、次の回から効く。

``data/award_marks.json``:
  marks   ASIN → [[賞, 年, 段階, シリーズか], …]     awards.marks_of がページに出す
  judged  ASIN → {"賞|年|一覧の商品名": 答え}
"""
from __future__ import annotations

import argparse
import collections
import json
import pathlib
import re
import sys
import time
from typing import Any, Callable, Dict, List, NamedTuple, Optional

import awards
import maker_evidence as me
import play_facts

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
KEEP_RATE = 0.7            # 作り直して印が前のこの割合より減ったら、前の分を残す
AI_BUDGET_S = 240          # 1 回で AI に聞く時間。残りは次の回
AI_WAIT_S = 60             # 1 組の答えを待つ時間 (ふだん 2〜3 秒)。3 回試すので、固まっても 240+200 秒で終わり、答えを書き残せる
ANSWERS = ("same", "series", "other")

# どの品にも付く言葉。似ているかを測るときは外す
_COMMON = re.compile("アンパンマン|シリーズ|セット|おもちゃ|知育玩具|ポケットモンスター|ポケモン|シルバニアファミリー|トミカ"
                     "|プラレール|ドラえもん|すみっコぐらし|ディズニー|サンリオキャラクターズ|[（(][^（）()]*[）)]")
_LIKE_NAME, _LIKE_TITLE = 0.6, 0.7
CLAIMED_MAX = 8            # 商品名か説明に賞の名前があるのに似た受賞が無い品は、同じ会社の受賞をこの数まで聞く (「Bunchems!」と「バンチェムズ」)


class Win(NamedTuple):
    award: str
    year: Any
    rank: str
    name: str
    makers: tuple               # 会社の欄に書いてある名前
    companies: frozenset        # 同じ会社を、ブランドの表の名前にそろえたもの
    ids: frozenset
    like: tuple                 # 一覧の商品名と、似かたを測る 2 文字ずつの組。題が 2 つある賞は 2 つ

    @property
    def key(self) -> str:
        return f"{self.award}|{self.year}|{self.name}"


class Wins:
    """受賞の一覧。4 千件 × 3 千品を全部は比べないように、会社と番号で引く。"""

    def __init__(self, rows: list[Win]):
        self.by_id: dict[str, list[Win]] = collections.defaultdict(list)
        self.by_maker: dict[str, list[Win]] = collections.defaultdict(list)
        self.by_company: dict[str, list[Win]] = collections.defaultdict(list)
        self.by_award: dict[str, list[Win]] = collections.defaultdict(list)
        self.by_key = {w.key: w for w in rows}
        self.no_maker = [w for w in rows if not w.makers and not awards.AWARDS[w.award].book]
        for w in rows:
            self.by_award[w.award].append(w)
            for i in w.ids:
                self.by_id[i].append(w)
            if not awards.AWARDS[w.award].book:          # 絵本は番号 (ISBN) だけで決める
                for m in w.makers:
                    self.by_maker[m].append(w)
                for c in w.companies:
                    self.by_company[c].append(w)

    def near(self, x: dict[str, Any]) -> list[Win]:
        """会社が同じ受賞。会社の名前は、ブランドか Amazon の題のどこかにあればよい。"""
        where, own = me.key_of(x["raw"]) + "\n" + me.key_of(x["title"]), me.key_of(x["brand"].canonical)
        found = [*self.by_company.get(x["brand"].canonical, ()),
                 *(w for m, ws in self.by_maker.items() if m in where or len(own) >= 3 and m.startswith(own) for w in ws)]
        return list({w.key: w for w in found}.values())


def load_wins(repo_root: Optional[pathlib.Path] = None) -> Wins:
    out = []
    for key in awards.AWARDS:
        for year, rank, name, maker, ids in awards.load(key, repo_root)["rows"]:
            makers = me.makers_in(maker)
            out.append(Win(key, year, rank, name, tuple(k for k in map(me.key_of, makers) if len(k) >= 2),
                           frozenset(map(me.company_key, makers)), frozenset(ids),
                           tuple((n, _grams(_plain(n))) for n in name.split(" / "))))
    out.sort(key=lambda w: awards.is_top(w.rank))         # 同じ品が大賞と優秀賞の両方にあれば、後に置いた大賞が残る
    return Wins(out)


def _plain(s: str) -> str:
    return me.key_of(_COMMON.sub("", me.nfkc(s)))


def _grams(s: str) -> frozenset:
    return frozenset(s[i:i + 2] for i in range(len(s) - 1))


def _likeness(w: Win, name: frozenset, title: frozenset) -> tuple[float, float]:
    """一覧の商品名が、商品名と Amazon の題にどれだけ入っているか。"""
    like = w.like[0][1]
    if len(like) < 2 or len(name) < 2:
        return 0.0, 0.0
    return len(like & name) / min(len(like), len(name)), len(like & title) / len(like)


def _named(name: str, text: str) -> bool:
    """ゲームの題が、ひと続きの言葉として入っているか。「ブロックス」は「ナンバーブロックス」には入っていない。"""
    for m in re.finditer(r"[\W_]*".join(map(re.escape, me.key_of(name))), text):
        around = text[max(0, m.start() - 1):m.start() + 1], text[m.end() - 1:m.end() + 1]
        if not any(re.fullmatch(r"[ァ-ヶー]{2}|[a-z]{2}", a) for a in around):
            return True
    return False


def candidates(x: dict[str, Any], wins: Wins) -> dict[str, list[Win]]:
    """"id" = 番号が同じ / "name" = 会社と名前が同じ / "ask" = AI に聞く。"""
    out: dict[str, list[Win]] = {"id": [w for i in (x["asin"], str(x["jan"] or "")) for w in wins.by_id.get(i, ())],
                                 "name": [], "ask": []}
    done = {w.award for w in out["id"]}
    brands = {me.key_of(b) for b in (x["raw"], x["brand"].canonical, *re.split(r"[()（）\s]+", x["raw"]))}
    mine, title, both = _grams(_plain(x["name"])), _grams(me.key_of(x["title"])), me.key_of(x["name"] + x["title"])
    claimed: list[tuple[float, Win]] = []
    for w in wins.near(x):
        if w.award in done:
            continue
        words = sorted({b for b in (*brands, *w.makers) if len(b) >= 2}, key=len, reverse=True)
        core = me.core_of(w.name, words)
        if len(core) >= 3 and core == me.core_of(x["name"], words):
            out["name"].append(w)
            continue
        by_name, by_title = _likeness(w, mine, title)
        if by_name >= _LIKE_NAME or by_title >= _LIKE_TITLE:
            out["ask"].append(w)
        elif w.award in x["said"]:
            claimed.append((max(by_name, by_title), w))
    done |= {w.award for w in out["name"]}
    alike = {w.award for w in out["ask"]}
    claimed.sort(key=lambda c: (-c[0], -awards.year_no(c[1].year)))
    out["ask"] += [w for _, w in claimed if w.award not in alike][:CLAIMED_MAX]
    # 商品名か説明に賞の名前があるのに、会社が合わない品 (受賞は作った会社、出品は売る会社の名前)
    near = {w.key for ws in out.values() for w in ws}
    for w in (w for a in x["said"] - done for w in wins.by_award[a] if w.makers and w.key not in near):
        if max(_likeness(w, mine, title)) >= _LIKE_NAME:
            out["ask"].append(w)
    if x["game"]:                                        # 会社が書いていない一覧は、題がそのまま入っている品だけ
        texts = [me.nfkc(x[k]).lower() for k in ("name", "title")]
        out["ask"] += [w for w in wins.no_maker if any(len(me.key_of(n)) >= 3 and me.key_of(n) in both and
                                                       any(_named(n, t) for t in texts) for n, _ in w.like)]
    out["ask"] = [w for w in out["ask"] if w.award not in done]
    return out


# ---------------------------------------------------------------- AI に聞く

PROMPT = """賞をとった商品と、店で売っている商品が、同じ品かを見分けてください。売っている商品に「この賞を受賞」と書いてうそにならないかを決めるためです。

same = 同じ品。違いが、書き方・会社名の有無・色や柄・説明の言葉だけのとき
  例: 受賞「コリドール」 売り物「ギガミック コリドール ボードゲーム」 → same
series = 受賞したのが、1 つの品ではなく「○○シリーズ」や、ブロック・粘土などの商品全体の名前で、売り物がその中の 1 つのとき
  例: 受賞「くみくみブロックシリーズ」 売り物「くみくみブロック 100 ピース」 → series
other = 別の品。次のどれかに当てはまるとき
  - 受賞した品の名前に、別の遊び・別のキャラクターや作品・上の型・小さい型・続編を表す言葉が付いている。例: 受賞「コリドール」 売り物「コリドール ミニ」 → other / 受賞「歌うくまさん」 売り物「歌うくまさん パンダ」 → other
  - 受賞したのも売り物も同じブランドだが、別々の商品。例: 受賞「くみくみブロック 観覧車セット」 売り物「くみくみブロック 恐竜セット」 → other
  - 売り物が、受賞した品に足して使う追加の部品
  - 受賞した年が古く、売り物は名前の似た新しい型と思われる
迷ったら other。

受賞した商品: {won}（{company}・{year}年）
売っている商品: {name}
売っている商品の題: {title}
売っている商品の作り手: {maker}

答え:"""
_SCHEMA = {"type": "object", "properties": {"answer": {"type": "string", "enum": list(ANSWERS)}}, "required": ["answer"]}


def judge(x: dict[str, Any], w: Win, ask: Callable[..., str]) -> str:
    """1 組ずつ聞く。まとめて聞くと、同じブランドの別の品まで series と答えた (2026-12-28)。読めなければ空。"""
    got = ask(PROMPT.format(won=w.name, company="・".join(w.makers) or "ボードゲーム", year=w.year, name=x["name"],
                            title=x["title"][:200], maker=x["raw"]), 60, _SCHEMA)
    try:
        said = json.loads(got).get("answer")
    except (ValueError, AttributeError):
        return ""
    return said if said in ANSWERS else ""


# ---------------------------------------------------------------- まとめる

def items_of(root: pathlib.Path) -> list[dict[str, Any]]:
    out = {}
    names = {k: me.key_of(a.name) for k, a in awards.AWARDS.items()}
    for x in me.products(root):                           # 記事が 2 本ある品は新しいほう
        text = me.key_of(x["title"] + " ".join(x["features"]))
        x["said"] = {k for k, name in names.items() if name in text}      # 商品名か説明に名前が出てくる賞
        x["game"] = (play_facts.load(x["asin"], root) or {}).get("kind") == "game"
        out[x["asin"]] = x
    return list(out.values())


def _by_series(w: Win, x: dict[str, Any]) -> bool:
    """賞が「○○シリーズ」に出ていて、この品はその 1 つ。"""
    return "シリーズ" in w.name and "シリーズ" not in x["name"]


def _pick(found: list[tuple[int, Win, bool]]) -> list[awards.Row]:
    """賞ごとに 1 つ。確かな決め方 → 上の段階 → 新しい年の順に選ぶ。"""
    best: dict[str, tuple[Any, Win, bool]] = {}
    for how, w, series in found:
        rank = (how, series, not awards.is_top(w.rank), -awards.year_no(w.year))
        if w.award not in best or rank < best[w.award][0]:
            best[w.award] = (rank, w, series)
    return [[w.award, w.year, w.rank, int(series)] for _, w, series in (best[k] for k in awards.AWARDS if k in best)]


def refresh(repo_root: Optional[pathlib.Path] = None, ask: Optional[Callable[..., str]] = None,
            budget: float = AI_BUDGET_S) -> dict[str, int]:
    root = repo_root or REPO_ROOT
    path = root / awards.MARKS_PATH
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    judged: dict[str, dict[str, str]] = data.get("judged") or {}
    wins, until = load_wins(root), time.monotonic() + budget
    n: Dict[str, int] = collections.Counter()
    marks: dict[str, list[awards.Row]] = {}
    for x in items_of(root):
        found = candidates(x, wins)
        have = judged.setdefault(x["asin"], {})
        for w in found["ask"]:
            if w.key in have or not ask or time.monotonic() >= until:
                continue
            try:
                said = judge(x, w, ask)
            except (play_facts.ReadError, play_facts._Loop) as e:      # AI が止まっている。残りは次の回に聞く
                print(f"award_match: AI が応答しない ({type(e).__name__})", file=sys.stderr)
                ask = None
                continue
            n["asked"] += 1
            if said:
                have[w.key] = said
        n["waiting"] += sum(w.key not in have for w in found["ask"])
        won = [(0, w, _by_series(w, x)) for w in found["id"]] + [(1, w, False) for w in found["name"]]
        sure = {w.award for _, w, _ in won}               # 一度同じ品と決まった組は、似かたの決まりを変えても残す
        won += [(2, w, said == "series" or _by_series(w, x)) for key, said in have.items()
                if said in ("same", "series") and (w := wins.by_key.get(key)) and w.award not in sure]
        if won:
            marks[x["asin"]] = _pick(won)
    old = data.get("marks") or {}
    if len(marks) < KEEP_RATE * len(old):                 # 急に減ったのは、写しか記事が欠けた日
        print(f"award_match: 印が {len(old)} → {len(marks)} 品に減ったので、前のまま残す", file=sys.stderr)
        marks = old
    write({"marks": marks, "judged": {a: v for a, v in judged.items() if v}}, path)
    return {"marks": len(marks), "new": len(set(marks) - set(old)), **n}


def write(data: dict[str, Any], path: pathlib.Path) -> None:
    """1 品 1 行。"""
    def rows(d: dict[str, Any]) -> str:
        return ",\n".join(f"  {json.dumps(k)}: {json.dumps(d[k], ensure_ascii=False, sort_keys=isinstance(d[k], dict))}"
                          for k in sorted(d))
    path.write_bytes(f'{{\n "marks": {{\n{rows(data["marks"])}\n }},\n "judged": {{\n{rows(data["judged"])}\n }}\n}}\n'
                     .encode("utf-8"))
    awards.forget()


def main(argv: Optional[List[str]] = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cmd", choices=("refresh",))
    ap.add_argument("--no-ai", action="store_true", help="番号と名前だけで決まる分だけ")
    ap.add_argument("--budget", type=float, default=AI_BUDGET_S, help="AI に聞く秒数")
    a = ap.parse_args(argv)
    print("award_match:", refresh(ask=None if a.no_ai else play_facts.ollama(timeout=AI_WAIT_S), budget=a.budget))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
