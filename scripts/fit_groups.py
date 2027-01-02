"""「わが家に合う？」の目安を替える、おもちゃの 3 つの組 (navi-brain#293・K 2026-12-27)。

  link    つなげて遊ぶ (変身アイテム・ベイブレード・プラレールなど)   これだけで遊べる？
  digital 電子の遊び (たまごっち・子ども用のスマホやパソコンなど)     何ができる？
  touch   手ざわり (スクイーズ・フィジェット)                         どんな感触？

替わるのは目安の欄だけ。**総合点・レーダー・「同じ種類のふつう」には使わない** (種類ごとに点の軸を替えると、
点の並びが今より悪くなることを確かめてある)。

分け方は 2 段で、両方が同じ組と言った品だけを分ける。食い違った品は今までの目安のまま:
  1. 売り場の名前と商品名の決まり (``candidates``)
  2. K8 の中の AI に「買う前にいちばん困る問い」で 10 の組に分けさせる (``CLASS_PROMPT``)

つなげて遊ぶ組の「別に要る物」は AI に読ませ、原文にその名前があるときだけ使う (``clean_link``)。
電子・手ざわりの答えは、原文の言葉を数えるだけで出す (``read_rules``。保存せず、ページを作るたびに数える)。

組を足すときは GROUPS と CLASS_PROMPT、答えの出し方、decide_panel.py の目安を足す。足してよい目安は、検索からの訪問の
5% 以上・今の目安が足りない・材料が半分以上の品にある・分け方の一致が 95% 以上、の 4 つ。
"""
from __future__ import annotations

import json
import re
import unicodedata
from typing import Any, Callable, Iterable, NamedTuple

_NEVER = re.compile(r"(?!)")


class Group(NamedTuple):
    letter: str             # CLASS_PROMPT の記号
    nodes: re.Pattern       # 売り場の名前
    names: re.Pattern       # 商品名
    not_names: re.Pattern   # 商品名にあれば外す
    not_nodes: re.Pattern = _NEVER


GROUPS: dict[str, Group] = {
    "link": Group(
        "A",
        re.compile(r"なりきりアイテム|ステッキ・ワンド|改造対戦型|ベイブレード|プラレール|線路|仮面ライダー|スーパー戦隊|プリキュア|スロットカー|ミニ四駆"),
        re.compile(r"^DX|変身|ベイブレード|\b(?:BX|UX|CX)-\d|プラレール|GraviTrax|グラヴィ|プリキュア|BRIO|ブリオ|木製(?:レール|電車)|レールセット"
                   r"|シンカリオン|ミニ四駆|カプセム|ゼッツ|ガヴ", re.I),
        re.compile(r"ぬりえ|つみき|積み木|ブロック|シール(?:ブック|セット)?$|パズル|かるた|トランプ|お医者さん|おまわりさん|パッド$")),
    "digital": Group(
        "B",
        re.compile(r"ハンドヘルドゲーム|^たまごっち$|電動ロボット|子ども用パソコン|キッズカメラ|子ども用カメラ|おうちで機種変更"),
        re.compile(r"たまごっち|Tamagotchi|デジヴァイス|デジモン|スマホ|フォンすま|キッズフォン|トイカメラ|キッズカメラ|タブレット|パソコン"
                   r"|Fire HD.*キッズ|ロボット(?:犬|子猫)|人型ロボット|トランシーバー|ぷにるんず", re.I),
        re.compile(r"ケース|フィルム|キャリー|ストラップ|シール|しーる|ステッカー|キーホルダー|マスコット|カバー|フォルダー|ボックス"
                   r"|ハンディファン|ブーツ|ヘアゴム|アクセ|ロボット用|スケーター")),
    "touch": Group(
        "D",
        re.compile(r"スクイーズ|フィジェット"),
        re.compile(r"スクイーズ|フィジェット|ハンドスピナー|プッシュポップ|ぷにっこ|クッシュボール|ストレスボール|NeeDoh|ニードー", re.I),
        re.compile(r"電動|ゲーム|光る"),
        re.compile(r"ブロック")),
}
# 電池を使わない・本体が無いと動かない物は「電子の遊び」ではない (名前がたまごっちの飾りなど)
_NO_POWER = re.compile(r"電池\s*[・:：]?\s*(?:不要|使用しません|は使用しません)|専用ソフト")


def candidates(name: str, nodes: Iterable[str], texts: Iterable[str] = ()) -> list[str]:
    """決まりで当たる組。``texts`` は商品の原文と仕様の文。"""
    out = []
    nodes = [str(n) for n in nodes]
    for key, g in GROUPS.items():
        if g.not_names.search(name) or any(g.not_nodes.search(n) for n in nodes):
            continue
        if g.names.search(name) or any(g.nodes.search(n) for n in nodes):
            out.append(key)
    if "digital" in out and _NO_POWER.search(" / ".join(map(str, texts))):
        out.remove("digital")
    return out


CLASS_PROMPT = """次のおもちゃを、買う人が買う前にいちばん困る問いで 1 つに分けてください。
A = つなげて遊ぶ: 変身ベルト・変身アイテム・なりきり武器・ベイブレード・プラレール・レールやコースの玩具など、同じシリーズの別の品とつないだり、別の品が無いと遊べなかったりする物。「これだけで遊べる？」が問い
B = 電子の遊び: たまごっち・携帯ゲーム・子ども用のスマホ/カメラ/タブレット/パソコン・電動ロボット。「何ができる？ 電源は？」が問い
C = 作って遊ぶ: 手芸・粘土・シール・お絵かき・実験や工作のキット。「何個作れて、何を用意する？」が問い
D = 手ざわり: スクイーズ・フィジェット・スピナー。「どんな感触？」が問い
E = 乗る・体を動かす: 乗用・三輪車・キックボード・室内遊具・トランポリン。「何 kg まで？ 置ける？」が問い
F = 赤ちゃん: ラトル・歯固め・メリー・布のおもちゃなど主に 2 歳未満向け。「何か月から？ 洗える？」が問い
G = 音・ことば: 楽器・音の出る絵本・英語やことばの図鑑。「何が収録？ 音量は？」が問い
H = ブロック・積み木。「何ピース？ 何と合う？」が問い
I = 水鉄砲・スポンジ弾の銃
Z = どれでもない（ごっこの道具・飾り・文具・身につける物・ケースやフィルムなどの付属品・ミニカー・外遊びの小物・おもちゃ以外など）
出力は 1 品 1 行で、必ず「番号=記号」だけ。

"""


def class_text(name: str, nodes: list[str], features: Iterable[Any]) -> str:
    raw = re.sub(r"\s+", " ", " ".join(map(str, features)))
    return f"{name[:60]}｜売り場: {'・'.join(nodes[:4])[:60]}｜{raw[:150]}"


def parse_class(text: str) -> dict[int, str]:
    return {int(n): c for n, c in re.findall(r"(?m)^\s*(\d+)\s*[=＝:：.]?\s*([A-IZ])\b", text)}


def agreed(cands: list[str], letter: str) -> str:
    """決まりと AI が同じ組を言えばその組、違えば空。"""
    return next((k for k in cands if GROUPS[k].letter == letter), "")


# ---------------------------------------------------------------- 読ませる文

# 記事のどの文を読ませるか。答えが書いてある文だけを拾い、長さをそろえる
_KEY = re.compile(r"別売|別途|別に|必要|要る|連動|つなが|つなげ|つなぐ|組み合わ|装填|セット内容|内容品|付属|同梱|入り|ランダム|選べ|単体|だけで|対応")
_ONLY_BATTERY = re.compile(r"^(?!.*(?:レール|車両|スタジアム|ランチャー|本体|ベルト|ドライバー|スターター)[^。]*(?:別売|必須|別途|必ず)"
                           r"|.*別売[^。]*(?:レール|車両|スタジアム|ランチャー|本体|ベルト|ドライバー|スターター)).*電池")
_SKIP = {"sources", "citations", "url"}


def _strings(x: Any) -> Iterable[str]:
    if isinstance(x, str):
        yield x
    elif isinstance(x, (list, tuple)):
        for y in x:
            yield from _strings(y)
    elif isinstance(x, dict):
        for k, y in x.items():
            if k not in _SKIP:
                yield from _strings(y)


def link_text(article: dict[str, Any], item: dict[str, Any] | None) -> str:
    """商品名・Amazon の原文・仕様と、記事の中で「別に要る物」や「つながる相手」に触れている文。"""
    picked: list[str] = []
    for key in ("technical_specs", "product", "narrative", "faq", "buying_guide"):
        for text in _strings(article.get(key)):
            for s in re.split(r"(?<=[。！？])", re.sub(r"<[^>]+>", "", text)):
                s = s.strip()
                if _KEY.search(s) and s not in picked and not _ONLY_BATTERY.search(s):
                    picked.append(s)
    name = str((article.get("product") or {}).get("name") or "")
    raw = " / ".join(map(str, (item or {}).get("features") or []))
    specs = json.dumps(article.get("technical_specs"), ensure_ascii=False)
    return re.sub(r"\s+", " ", f"{name[:60]}｜商品の原文: {raw[:300]}｜仕様: {specs[:200]}｜記事の文: {' / '.join(picked)[:560]}")


# ---------------------------------------------------------------- 質問と答え

LINK_PROMPT = """次の商品について、書いてある文だけを根拠に答えてください。商品知識で補わないこと。答えは改行や字下げの無い 1 行の JSON で書く。
要る物 = この商品で遊ぶために、別に買わないといけないと書いてある物の名前（「別売」「必要」「単体では遊べない」「付属しない」と書いてある、遊ぶ場所・発射する道具・本体・ベルト・レール・車両など）。文にある言葉のまま 2 つまで。電池・充電器・店の特典は書かない。無ければ空
広がる物 = 無くてもこの商品だけで遊べるが、つなぐ・組み合わせると遊びや音が増えると書いてある別の商品の名前。文にある言葉のまま 2 つまで。無ければ空
単体で遊べる = この商品だけで遊べると文から言えるなら はい、遊べないなら いいえ、どちらとも書いていなければ 不明
中身 = この商品の箱に入っている物の名前。文にある言葉のまま 3 つまで。書いていなければ空
ランダム = 中身や色を選べないなら true
"""


def _list(limit: int) -> dict[str, Any]:
    return {"type": "array", "maxItems": limit, "items": {"type": "string"}}


_LINK_FIELDS = {"要る物": _list(2), "広がる物": _list(2), "単体で遊べる": {"type": "string", "enum": ["はい", "いいえ", "不明"]},
                "中身": _list(3), "ランダム": {"type": "boolean"}}
# Ollama に渡す答えの形 (JSON Schema)。行で答えさせると形が崩れ、まとめて聞くと隣の品の答えが混ざる
LINK_SCHEMA = {"type": "object", "properties": _LINK_FIELDS, "required": list(_LINK_FIELDS)}

_VAGUE = re.compile(r"^(?:別売(?:り)?(?:の)?(?:商品|品|パーツ|アイテム|セット)?|本体|本品|本商品|商品|従来商品|単体|シリーズ|セット|パーツ|空|一式|取扱説明書|対戦相手|専用の?(?:部品|パーツ|アイテム)?"
                    r"|説明書|保証書|他の(?:商品|品)|なし|無し|不明|.*(?:電池|充電|特典|単\s*[1-5一二三四五]|LR\s?\d|CR\s?\d).*"
                    r"|.*(?:など|付属|プラスドライバー).*|.*(?:場所|スペース|お手入れ|大人|保護者|組み立て|遊び|操作|放送|時|こと|もの|サポート|費用|送料))$")
_LEAD_IN = re.compile(r"^(?:お?手持ちの|お持ちの|既存の|別の|別売(?:り)?の?|市販の|ほかの|他の|異なる|各種|いつもの|お好みの)\s*|\s*[（(][^（）()]*[）)]$|\s*(?:等|など)$")
# 「要る物」「広がる物」は、その名前と同じ文に、この手がかりがあるときだけ使う
_NEED_CUE = re.compile(r"(?<!確認が)(?<!注意が)(?<!配慮が)(?<!確かめる)(?<!確認する)必要(?!は?(?:あり|ござい)ません|は?ない|なし)|必須(?!では|級)|必ず|要る|要り|だけでは|単体では|のみでは|(?:付属|同梱|含まれ)[^。]{0,8}(?:ない|ません|ず|なし)"
                       r"|^(?!.*(?:組み合わ|拡張|広が|つな[がげい]|対応|連動|装填|セットでき|セットして|付けられ|付けて|取り付け|積み重ね|高く)).*(?:別売|別途|別に)")
# ほかの商品の話・すすめているだけの文は、「別に要る」の根拠にしない
_OTHER = re.compile(r"候補になり|こちらは|と比べ")
_ADVICE = re.compile(r"おすすめ|オススメ|半減")
_MORE_CUE = re.compile(r"別売|手持ち|既存|つな|繋|組み合わ|組合|連動|一緒に|対応|互換|拡張|追加|装填|セット(?:できる|して)|合体|シリーズ")
# 「これだけでは遊べない」とはっきり書いてある
_CANNOT = re.compile(r"(?:単体|だけ|のみ)では[^。]{0,10}(?:遊べ|使え|走|動|でき)[^。]{0,4}(?:ない|ません|ず)|遊ぶには[^。]{0,24}(?:必要|要る|要り)")
_ALONE = re.compile(r"(?:だけ|単体|これ一つ|これ1つ)で(?:も|十分)?[^。]{0,6}遊べ(?!ない|ません|ず|るわけ)")
# これがあるのに要る物を言えない品には、「これだけで遊べる」と言わない
_NOT_ALONE = re.compile(_CANNOT.pattern + r"|(?:別途|別に|別売)[^。]{0,14}(?:必要|要る|要り)|単体遊び")
# 箱に入っていないと書いてある文。「箱の中身」かどうかを確かめるのに使う
_OUTSIDE = re.compile(r"^(?!.*(?:別売|別途|(?:付属|同梱|含まれ)[^。]{0,8}(?:ない|ません|ず|なし)))")
# 同じ物を 2 通りに呼んでいるとき、1 つだけにする。ベルトは名前のある (長い) 方、ほかは短い方
_SAME = (r"ドライバー|ベルト", r"車両|列車|機関車|電車", r"(?<!プラ)レール(?!車両)", r"スターターセット|基本セット", r"スタジアム", r"ランチャー")
# 箱に入っていると書いてある文。そこに出てくる名前は「つなぐと広がる」相手ではない
_INSIDE = re.compile(r"揃う|揃った|揃って|そろう|そろって|セット内容|同梱|付属の|が付属(?!し)|付属し(?!ない|ません|ておら)|入って(?!いない|いません)")
# 同じシリーズのほかの品のページで「別に要る」と言っている物。箱に入っていると書いていなければ「これだけで遊べる」と言わない
_SERIES_NEEDS = ((r"ベイブレード|BEYBLADE|BBXProject", r"スタジアム|オールインワン|エントリーセット"),
                 (r"^[^｜]*プラレール", r"(?<!プラ)(?<!モノ)レール|セット|セレクション"))
# 無くても遊べる飾りは「別に要る物」にしない
_DECOR = re.compile(r"情景|トンネル|駅|フィギュア|アクセサリ")


_PARTS = re.compile(r"[。！？｜]| / |\", \"")
_SEP = r"[\s　「」『』\"'“”（）()・,、]"


def _found(word: str, text: str) -> bool:
    """原文にその名前があるか (かっこ・読点・空白の違いは見ない)。
    「プラレール」を途中で切った「プラ」のような名前は、あるとは見なさない。"""
    letters = [re.escape(c) for c in re.sub(_SEP, "", word)]
    kana = r"[ァ-ヴー]"
    if not letters:
        return False
    head = rf"(?<!{kana})" if len(word) < 4 and re.match(kana, word) else ""
    tail = rf"(?!{kana})" if re.search(kana + "$", word) else ""
    return bool(re.search(head + rf"{_SEP}*".join(letters) + tail, text, re.I))


def _title(source: str) -> str:
    """link_text の先頭の商品名。"""
    return source.split("｜")[0] if "｜" in source else ""


def _short(word: str, title: str) -> str:
    """長い名前から、商品名と同じシリーズ名を外す。「〇〇シリーズ専用スタジアム」は「専用スタジアム」、
    GraviTrax の品の「GraviTrax スターターセット」は「スターターセット」。"""
    if len(word) > 10 and re.search(r".専用の?[^の]{3}", word):
        return word[word.index("専用", 1):]
    for series in title.split():
        rest = re.sub(r"^\s*(?:World)?\s*(?:シリーズ)?の?\s*", "", word[len(series):], flags=re.I) if word.startswith(series) else ""
        if len(word) > 14 and len(series) >= 4 and len(rest) >= 4 and re.match(r"(?![にとではへや用])[^（(]*[ぁ-んァ-ヶ一-龥]", rest):
            return _LEAD_IN.sub("", rest)
    return word


def _needs(word: str, sentence: str) -> bool:
    """この文が「その物が別に要る」と言っているか。「付属の〇〇が必要」は、箱に入っている物の話。"""
    return bool(_NEED_CUE.search(sentence)) and not _OTHER.search(sentence) and not _ADVICE.search(sentence) \
        and not re.search(rf"付属の[^。、]{{0,4}}{re.escape(word)}", sentence)


def _grows(word: str, sentence: str) -> bool:
    """この文が「その物とつなぐと広がる」と言っているか。「〇〇への変身」の〇〇は姿の名前で、買える物ではない。"""
    return bool(_MORE_CUE.search(sentence)) and not _OTHER.search(sentence) \
        and not re.search(rf"{re.escape(word)}」?(?:への|に)変身", sentence)


def _names(value: Any, source: str, limit: int, longest: int, cue: Callable[[str, str], Any] | None = None,
           same: tuple[str, ...] = ()) -> list[str]:
    """原文にそのままある物の名前だけを残す。``cue`` (名前, 文) があれば、手がかりのある文に出てくるものだけ。
    ``same`` は同じ物の呼び方で、1 つだけにする。"""
    parts, title = _PARTS.split(source), _title(source)
    out: list[str] = []
    for word in value if isinstance(value, list) else ():
        word = _LEAD_IN.sub("", str(word).strip()).strip("「」『』 　")
        word += "」" * (word.count("「") - word.count("」"))
        if not any(_found(word, s) and (cue is None or cue(word, s)) for s in parts):
            continue
        word = _short(word, title)
        if 2 <= len(word) <= longest and not _VAGUE.match(word) and word not in out:
            out.append(word)
    for pattern in same:
        hit = [w for w in out if re.search(pattern, w)]
        out = [w for w in out if w not in hit or w == (max if pattern == _SAME[0] else min)(hit, key=len)]
    return out[:limit]


def _in_box(name: str, box: list[str]) -> bool:
    """箱の中身にもう入っているか。「ランチャー」は「ワインダーランチャー」が入っていれば要らない。
    「ランチャーグリップ」「プラスドライバー」のような別の物では、入っていると見なさない。"""
    return name in box or any(re.search(rf"{k}(?![ァ-ヴー])", name) and any(re.search(rf"(?<!プラス){k}(?![ァ-ヴー])", b) for b in box)
                              for k in ("ランチャー", "スタジアム", "ドライバー"))


def _for_more(name: str, source: str) -> bool:
    """要ると書いてあるのは、変身・合体・コース作りのように遊びを広げるときだけか (武器・車両など)。"""
    found = [s for s in _PARTS.split(source) if _found(name, s) and _needs(name, s)]
    return all(re.search(r"変身|合体|連動|必殺|拡張|広げ|つなげ|本格|本来|コース|持ってい(?:ない|なければ)|未所有", s) for s in found)


def clean_link(row: dict[str, Any], source: str) -> dict[str, Any]:
    """AI の答えのうち、原文で確かめられたものだけを残す。書いていないことは残さない。

    need = 別に要る物、alone = これだけで遊べる、more = つなぐと広がる物、box = 箱の中身、blind = 中身を選べない"""
    out: dict[str, Any] = {}
    title = _title(source)
    asked = [str(w) for w in row.get("要る物") or [] if not re.search(r"収納|ケース|広さ|袋", str(w))]
    # 「要る物」と「中身」の両方に答えた物は、入っていると書いてあるときだけ中身にする
    box = [b for b in _names(row.get("中身"), source, 3, 18) if b not in asked or _names([b], source, 1, 18, lambda _, s: _OUTSIDE.search(s))]
    # 買い足す物・もう持っている物・この商品そのものは「別に要る物」ではない
    need = [n for n in _names([w for w in asked if not re.match(r"追加|既存|お?手持ち|お持ち", w)], source, 2, 16, _needs, _SAME)
            if not _DECOR.search(n) and not _in_box(n, box) and not _found(n, title)]
    alone = row.get("単体で遊べる") == "はい"
    if need and (alone or _ALONE.search(source)) and not _CANNOT.search(source) and all(_for_more(n, source) for n in need):
        need, alone = [], True      # 遊べるが、変身や合体には別の品が要る (武器・車両など)
    elif alone and (need or _NOT_ALONE.search(source)):
        alone = False
    if alone and any(re.search(series, source) and not re.search(partner, " ".join([title, *box])) for series, partner in _SERIES_NEEDS):
        alone = False
    # 「要る物」に答えたうち、要るとまでは書いていない物は「つなぐと広がる物」に回す
    more = [n for n in _names([*asked, *(row.get("広がる物") or [])], source, 4, 18, _grows, _SAME[:1])
            if len(n) > 2 and not _in_box(n, box)]
    if re.search(r"セット|キット", title):      # セットの名前が付く品だけ。単品の記事には別のセットの中身も書いてある
        more = [n for n in more if not any(_found(n, s) and _INSIDE.search(s) for s in _PARTS.split(source))]
    more = more[:2]
    if need:
        out["need"] = need
    elif alone:
        out["alone"] = 1
    if more and not need:
        out["more"] = more
    if box:
        out["box"] = box
    if row.get("ランダム") is True and re.search(r"ランダム|選べ|ブラインド|どれが", source):
        out["blind"] = 1
    return out


def parse(text: str) -> dict[str, Any] | None:
    try:
        row = json.loads(text)
    except ValueError:
        return None
    return row if isinstance(row, dict) else None


# ---------------------------------------------------------------- 電子・手ざわり: 原文の言葉を数える (AI は使わない)

# 決まった言葉から選ばせても、AI は書いていない感触やできることを答えた (12-27 実測)。原文の言葉を数える方が正しく、
# 決まりを直せば読み直さずにすぐページに出る。言葉: (目印, 数える言葉)
CAN = {
    "育てる": ("🥚", r"(?<!子)(?<!力を)(?<!心を)育て(?!玩具)|育成|お世話(?!にな)|進化(?!した|版|形|系)"), "ゲーム": ("🎮", r"ゲーム|クイズ"),
    "お勉強": ("📖", r"学習|勉強|ドリル|算数|さんすう|計算|ひらがな|カタカナ|あいうえお|漢字|\d{2,}\s*問"),
    "英語": ("🔤", r"英語(?!表記|版|の表記|表示|パッケージ)|英会話|英単語|アルファベット|ABC|バイリンガル|フォニックス"),
    "写真": ("📷", r"写真|撮影|撮れ|撮って|カメラ(?:機能|遊び|付き|で|が|も)|動画(?:撮影|を撮)"),
    "お絵かき": ("🎨", r"お絵かき|おえかき|お絵描き"), "歌・音楽": ("🎵", r"(?<![短和詩])歌(?!舞伎)|音楽|メロディ|\d\s*曲|リズム(?:遊び|ゲーム|に合わせ)"),
    "おしゃべり": ("💬", r"おしゃべり|しゃべ[るりっ]|話しかけ|会話|音声認識|返事"),
    "動く": ("🤖", r"(?<!持ち)歩[くいき]|走[るり]|前進|ダンス|踊|リモコン"), "プログラミング": ("🧠", r"プログラミング(?!で復活|(?:と|や|や、)キャラ|を再現)|コーディング"),
    "友だちと通信": ("📡", r"通信(?!販売|費|料|エラー|環境|規格|教育|制限)|ツーしん|友だち登録|(?:友達|友だち)と(?:つな|接続)"),
}
FEEL = {
    "もちもち": ("🍡", r"もちもち|モチモチ|もっちり|むにゅもち"), "ぷにぷに": ("🐾", r"ぷに(?!っこ|る)|プニ|むにむに"),
    "ふわふわ": ("☁️", r"ふわふわ|フワフワ|ふんわり|ふわっ"), "なめらか": ("🧈", r"しっとり|なめらか|滑らか"),
    "水のよう": ("💧", r"水感|水を閉じ|水のよう|水みたい|ウォーター"), "かため": ("💪", r"かため|硬め|固め|硬い|固い|最硬|硬さ"),
    "よくのびる": ("🪢", r"のびる|のびの|伸びる|伸ば"), "カチカチ押す": ("🔘", r"カチカチ|クリック|ポコポコ|ボタン|スイッチ"),
    "くるくる回す": ("🌀", r"回す|回し|回転|スピナー|スピン"), "折り曲げる": ("🔗", r"折り曲げ|曲げて"),
}
_BACK = (("ゆっくり", r"ゆっくり(?:と)?(?:元|戻|もど|復元)|低反発|じんわり"), ("すぐ", r"すぐ(?:に)?(?:元|戻|もど)|素早く(?:元|戻)|瞬時に|高反発"))
# 打ち消し・別売り・ほかの商品との比べ・「第2世代のプログラミング」のような別の意味。その文は数えない
_NOT = re.compile(r"ない|(?<!だけで)なく|ません|なし|無し|無い|不可|不要|非対応|ではなく|と違|異な|と比べ|に対し|競合|向いてい|適してい|候補に|重視するなら|別商品|別売|第\s*\d\s*世代")
# 何の数かが言葉だけで分かるものに限る (「28種類」だけでは分からない)
_AMOUNT = re.compile(r"(\d[\d,]*(?:万|千)?)\s*(メニュー|アプリ|問|単語|曲|モード|種類?(?:以上)?の(?:遊び|あそび|ゲーム|アプリ|メニュー))\s*(以上)?")
_AMOUNT_ORDER = ("メニュー", "アプリ", "種", "問", "単語", "曲", "モード")


def _sentences(article: dict[str, Any], item: dict[str, Any] | None) -> list[tuple[int, str]]:
    """(重み, 文)。商品名・Amazon の原文・仕様・特徴は 3、記事の文は 1。"""
    p = article.get("product") or {}
    out = [(3, str(p.get("name") or ""))]
    for weight, source in ((3, (item or {}).get("title")), (3, (item or {}).get("features")), (3, article.get("technical_specs")),
                           (3, p.get("features")), (3, p.get("pros")), (1, article.get("narrative")), (1, article.get("faq"))):
        for text in _strings(source):
            text = unicodedata.normalize("NFKC", re.sub(r"<[^>]+>", "", text))
            out += [(weight, s) for s in re.split(r"(?<=[。!?])|\n| / |【|】", text) if s.strip()]
    return out


def _count(table: dict[str, tuple[str, str]], rows: list[tuple[int, str]], limit: int) -> list[str]:
    """原文に多く出てくる順。商品の側に書いてあるか、記事に 3 文以上ある言葉だけ。打ち消しの文は数えない。"""
    score = {w: sum(n for n, s in rows if re.search(pat, s, re.I) and not _NOT.search(s)) for w, (_, pat) in table.items()}
    ranked = sorted((w for w in score if score[w] >= 3), key=lambda w: -score[w])
    return ranked[:limit]


def _says(rows: list[tuple[int, str]], pattern: str, plain: bool = True) -> bool:
    """``plain`` なら、打ち消しやほかの商品との比べの文を除く。"""
    return any(re.search(pattern, s) and not (plain and _NOT.search(s)) for _, s in rows)


def read_rules(group: str, article: dict[str, Any], item: dict[str, Any] | None) -> dict[str, Any]:
    """電子・手ざわりの目安。書いていないことは入れない。"""
    rows, out = _sentences(article, item), {}      # type: ignore[var-annotated]
    if group == "digital":
        out["can"] = _count(CAN, rows, 3)
        found = [m for _, s in rows if not _NOT.search(s) for m in _AMOUNT.finditer(s) if m[1] not in ("1", "2")]
        if found:
            m = min(found, key=lambda m: next(i for i, unit in enumerate(_AMOUNT_ORDER) if m[2].startswith(unit)))
            out["amount"] = f"{m[1]}{m[2]}{m[3] or ''}"
        if _says(rows, r"(?:ネット|Wi-?Fi|スマホ|スマートフォン|通信環境)[^。]{0,24}(?:繋がらない|つながらない|繋がりません|つながりません|不要|必要としない|必要ありません|接続できない|接続できません|なしで)|完全オフライン|オフライン(?:仕様|通信|専用)", plain=False):
            out["net"] = 0
        elif _says(rows, r"(?:Wi-?Fi|スマホ|スマートフォン|専用アプリ|インターネット(?:接続)?)(?:環境|の接続|との接続)?が(?:別途)?必要(?!あり|な[いく])"):
            out["net"] = 1
        if _says(rows, r"音量(?:を|の|が)?[^。]{0,8}(?:調整|調節|切り?替え|変え|段階|オフ)|消音|ミュート"):
            out["volume"] = 1
        if _says(rows, r"AC\s*アダプ(?!ター?[^、。]{0,6}(?:別売|なし|不要|非対応|は使))", plain=False):
            out["ac"] = 1
        return out
    out["feel"] = _count(FEEL, rows, 2)
    back = [word for word, pat in _BACK if _says(rows, pat)]
    if len(back) == 1:      # 両方書いてある品は言わない
        out["back"] = back[0]
    n = re.search(r"(?<![\d,.])(\d{1,3})\s*(?:個|点|本|種)\s*(?:セット|入り|組)", " / ".join(
        s for w, s in rows if w == 3 and "電池" not in s and not _NOT.search(s)))
    if n and 2 <= int(n[1]) <= 200:
        out["count"] = int(n[1])
    if _says(rows, r"水洗い(?:可|でき|OK|が可)|洗え[るま]|洗って"):
        out["wash"] = 1
    return out
