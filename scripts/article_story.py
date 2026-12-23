"""記事の「読み物の本文」(story) を作る部品 (navi-brain#287)。

これまでの本文 (narrative) は、節の見出しも運びも全記事で同じだった。story は、商品ごとに
「いちばんおもしろい一瞬」から始まる読み物で、記事 JSON の ``story`` に入る。ある記事では
build_post が narrative の代わりにページの先頭へ出す。無い記事の表示は変わらない。

    {"title": "…", "sections": [
        {"joiner": "の", "emoji": "🎮", "heading": "遊び方：3回たたくと玉が落ちる",
         "body": "markdown", "subsections": [{"heading": "…", "body": "markdown"}]}]}

H2 は「商品名 + の/は/と + 絵文字 + 話題：この商品の答え」(K 2026-12-23)。商品名は表示のときに
``product.name`` を付けるので、JSON には持たない (ほかの H2 と同じ名前になる)。

書き方の決まりと手本はプロンプトなので private の navi-brain (``jules/story/``) に置く。
出典の本文は書き手に渡すだけで、リポジトリには残さない (source_pages と同じ)。
"""
from __future__ import annotations

import json
import math
import re
import urllib.request
from pathlib import Path

STORY_DIR = "jules/story"
RULE_FILE = "RULE.md"
THIN_FILE = "RULE_THIN.md"

PAGE_CHARS = 2500        # 1 ページから渡す長さ
PAGE_MAX = 8
PAGE_TIMEOUT = 8.0
THIN_CHARS = 1500        # 出典と声の合計がこれ未満なら、短い記事にする
IMAGE_MAX = 6
IMAGE_MAX_BYTES = 3_000_000
SIBLING_MAX = 12

H2_RANGE = (2, 7)        # 指示は 4〜6 個 (短い記事は 2〜3 個)
HEADING_MAX = 45
BODY_CHARS = (300, 3200)
COPY_RUN = 50            # 出典の文とこれ以上続けて同じなら写し
SAMPLE_RUN = 30          # 手本の文とこれ以上続けて同じなら写し

# 絵文字は文字・数字・空白・約物でない記号の並び (異体字セレクタ・ZWJ を含む)
_H2_RE = re.compile(
    r"^(?P<name>.{1,60}?)[ 　]*(?P<joiner>の|は|と|を|が|で)[ 　]*"
    r"(?P<emoji>[\u2190-\u2bff\U0001f000-\U0001faff][\u200d\ufe0f\u2190-\u2bff\U0001f000-\U0001faff]*)"
    r"[ 　]*(?P<rest>.+)$")

# 全記事で同じになる見出し (今のテンプレートの文言と、その言い換え)
CLICHE_RE = re.compile(
    r"選ばれている理由|選ばれる理由|家庭での遊ばれ方|安全性で気になること|贈り物としての魅力|"
    r"プレゼントに選ぶなら|買うべき|レビュー傾向|似た商品とどう選び分ける|"
    r"^(?:まとめ|おわりに|さいごに|最後に|はじめに|魅力|特徴|ポイント|遊び方|しかけ)$")
# 書き手の裏方の言葉。読者には意味が無い
BACKSTAGE_RE = re.compile(
    r"(?:今回の|この|手元の|渡された)材料(?:から|に|で)は|材料に(?:は)?(?:無|な)い|プロンプト|"
    r"写真に写っているのは|確認できません|確認できませんでした|記載(?:は|が)(?:見当たり|ありま)せん|"
    r"情報(?:は|が)(?:見当たり|ありま)せん|裏取り")
# 自分で遊んだという書き方 (実際には遊んでいない)
FIRST_PERSON_RE = re.compile(
    r"(?:実際に|わたしも|私も|筆者も|編集部で)[^。]{0,12}(?:遊んで|使って|試して|触って)み(?:ました|ると)|"
    r"わが家(?:で|の)は|我が家(?:で|の)は|うちの(?:子|息子|娘)")
# 値段・販売の状況は毎日変わるので、価格の欄に任せる (#11926 と同じ考え)
PRICE_RE = re.compile(
    r"[0-9０-９][0-9０-９,，]*\s*円(?!玉|形|盤|柱|筒|周)|[￥¥]\s*[0-9０-９]|最安|在庫|セール中|割引|発売予定")
URL_RE = re.compile(r"https?://|\]\(")
TAG_RE = re.compile(r"<[A-Za-z/!]|\{\{|\{%")
ASIN_RE = re.compile(r"\bB0[A-Z0-9]{8}\b")


# ---------------------------------------------------------------- 読み取り

def parse(text):
    """書き手の Markdown を story にする。戻り値 (story か None, 直してほしいことの一覧)。"""
    lines = (text or "").replace("\r\n", "\n").strip().split("\n")
    while lines and not lines[0].startswith("# "):
        lines.pop(0)  # 前置き・コードブロックの囲い
    if not lines:
        return None, ["1 行目を「# 題」にして、記事の本文だけを出す"]
    if lines[-1].strip() == "```":
        lines.pop()
    story = {"title": lines[0][2:].strip(), "sections": []}
    problems, lead, target = [], [], None
    for line in lines[1:]:
        m = re.match(r"^(#{1,6})\s+(.*)$", line)
        if not m:
            (lead if target is None else target["_lines"]).append(line)
            continue
        level, head = len(m.group(1)), m.group(2).strip().strip("*").strip()
        if level == 2:
            h = _H2_RE.match(head)
            if not h:
                problems.append(f"H2「{head[:40]}」を「短い商品名 + の/は/と + 絵文字 1 つ + 話題：答え」の形にする")
            target = {"joiner": h["joiner"] if h else "の", "emoji": h["emoji"] if h else "",
                      "heading": (h["rest"] if h else head).strip(), "_lines": [], "subsections": []}
            story["sections"].append(target)
        elif level == 3 and story["sections"]:
            target = {"heading": head, "_lines": []}
            story["sections"][-1]["subsections"].append(target)
        else:
            problems.append(f"見出し「{head[:40]}」: 使ってよいのは H2 と、その下の H3 だけ")
    if any(x.strip() for x in lead):
        problems.append("題のすぐ下に本文がある。最初の H2 の下に入れる")
    for sec in story["sections"]:
        for part in [sec] + sec["subsections"]:
            part["body"] = "\n".join(part.pop("_lines")).strip()
    return story, problems


def parts(story):
    """(見出し, 本文) を上から順に返す。"""
    for sec in story.get("sections") or []:
        yield sec.get("heading") or "", sec.get("body") or ""
        for sub in sec.get("subsections") or []:
            yield sub.get("heading") or "", sub.get("body") or ""


def plain_text(story):
    """検査用の全文 (題・見出し・本文)。"""
    out = [story.get("title") or ""]
    for head, body in parts(story):
        out += [head, body]
    return "\n".join(x for x in out if x)


# ---------------------------------------------------------------- 検査

def problems_of(story):
    """story だけを見て分かる問題 (quality_gate も同じものを使う)。空なら合格。"""
    if not isinstance(story, dict) or not isinstance(story.get("sections"), list):
        return ["story が {title, sections[]} の形でない"]
    out = []
    sections = story["sections"]
    if not H2_RANGE[0] <= len(sections) <= H2_RANGE[1]:
        out.append(f"H2 が {len(sections)} 個。{H2_RANGE[0]}〜{H2_RANGE[1]} 個にする")
    if not str(story.get("title") or "").strip():
        out.append("題が無い")
    seen = set()
    for sec in sections:
        head = str(sec.get("heading") or "")
        if not sec.get("emoji"):
            out.append(f"H2「{head[:40]}」に絵文字が無い")
        if not re.search(r"[：:？?]", head):
            out.append(f"H2「{head[:40]}」は話題だけ。「話題：この商品の答え」にする")
        if not (sec.get("body") or "").strip() and not sec.get("subsections"):
            out.append(f"H2「{head[:40]}」の下に本文が無い")
        for sub in sec.get("subsections") or []:
            if not (sub.get("body") or "").strip():
                out.append(f"H3「{str(sub.get('heading') or '')[:40]}」の下に本文が無い")
    for head, _ in parts(story):
        topic = re.split(r"[：:]", head)
        if CLICHE_RE.search(head) or (len(topic) > 1 and CLICHE_RE.search(topic[-1].strip())):
            out.append(f"見出し「{head[:40]}」はどの商品にも使える決まり文句。この商品だけの事実にする")
        if len(head) > HEADING_MAX:
            out.append(f"見出し「{head[:40]}…」が長い ({len(head)} 字)。{HEADING_MAX} 字までにする")
        if head in seen:
            out.append(f"見出し「{head[:40]}」が 2 回ある")
        seen.add(head)
    text = plain_text(story)
    n = sum(len(re.sub(r"\s", "", b)) for _, b in parts(story))
    if not BODY_CHARS[0] <= n <= BODY_CHARS[1]:
        out.append(f"本文が {n} 字。{BODY_CHARS[0]}〜{BODY_CHARS[1]} 字にする")
    for rx, why in ((BACKSTAGE_RE, "書き手の裏方の言葉。読者に向けた文にするか、書かない"),
                    (FIRST_PERSON_RE, "自分で遊んだという書き方。だれかの記録として書く"),
                    (PRICE_RE, "値段・在庫は毎日変わる。書かない"),
                    (URL_RE, "リンク・URL は書かない"),
                    (TAG_RE, "HTML・テンプレートの記号は書かない"),
                    (ASIN_RE, "商品コードは書かない")):
        for m in list(rx.finditer(text))[:3]:
            around = text[max(0, m.start() - 12):m.end() + 12].replace("\n", " ")
            out.append(f"「…{around}…」: {why}")
    return out


def _norm(s):
    return re.sub(r"[\s*#|「」『』、。・,.!！?？:：()（）]", "", s or "")


def _shared_run(text, source, n):
    """text と source に n 字以上続けて同じ所があれば、その最初の n 字。"""
    if len(source) < n:
        return ""
    grams = {source[i:i + n] for i in range(len(source) - n + 1)}
    return next((text[i:i + n] for i in range(len(text) - n + 1) if text[i:i + n] in grams), "")


# 単位の言い換え (173mm → 17.3cm、0.5kg → 500g) は同じ数字とみる。(種類, 基準の単位での大きさ)
_UNITS = {"mm": ("len", 1), "cm": ("len", 10), "m": ("len", 1000),
          "g": ("mass", 1), "kg": ("mass", 1000), "ml": ("vol", 1), "l": ("vol", 1000)}
_UNIT_WORDS = {"ミリリットル": "ml", "リットル": "l", "ミリ": "mm", "センチ": "cm", "メートル": "m",
               "キログラム": "kg", "キロ": "kg", "グラム": "g"}
# 「50×80×14cm」は最後にだけ単位が付くので、後ろに続く寸法を飛ばして単位を読む
_NUM_UNIT_RE = re.compile(
    r"(?P<num>\d+(?:\.\d+)?)(?=(?:\s*(?:mm|cm|m)?\s*(?:\([^()]{1,4}\))?\s*[×xX*~〜～]\s*[^\d\s]{0,4}\d+(?:\.\d+)?)*"
    r"\s*[(（]?(?P<unit>mm|cm|ml|kg|m|g|l|" + "|".join(_UNIT_WORDS) + r")?(?![a-z]))", re.IGNORECASE)


def _number_items(text):
    """文中の数字を [(書かれたとおりの数字, (値, 単位か None))] で返す。"""
    text = (text or "").translate(str.maketrans("０１２３４５６７８９．，", "0123456789.,"))
    text = re.sub(r"(?<=\d),(?=\d{3})", "", text)
    out = []
    for m in _NUM_UNIT_RE.finditer(text):
        unit = m.group("unit")
        out.append((m.group("num"), (float(m.group("num")), _UNIT_WORDS.get(unit, (unit or "").lower() or None))))
    return out


def _same_number(v, unit, kv, kunit):
    """本文の v が材料の kv を書いたものとみてよいか (同じ値・単位の換算・小数の丸め)。"""
    values = [kv]
    if unit and kunit and unit != kunit and _UNITS[unit][0] == _UNITS[kunit][0]:
        values.append(kv * _UNITS[kunit][1] / _UNITS[unit][1])
    # 「79.98cm」を「約80cm」と書くのはよい。小数で書いたものは同じ値だけ
    return any(abs(v - k) < 1e-6 or (v >= 10 and v == int(v) and k != int(k) and abs(v - k) <= 0.5)
               for k in values)


def _numbers(text):
    return {v for _, v in _number_items(text)}


def problems_with_material(story, pages_text, material, samples):
    """渡した材料と突き合わせて分かる問題 (材料を持つ記事レーンだけが呼ぶ)。

    - 2 桁以上の数字が材料に無い (1 桁は「3つのパーツ」のように写真や数え上げから書ける)
    - 出典の文・手本の文をそのまま写している
    """
    out = []
    known = _numbers(material)
    unknown = []
    for num, (v, unit) in _number_items(plain_text(story)):
        # 1 桁の整数は写真や数え上げから書ける。小数は数え上げでは出ないので見る
        if len(num) >= 2 and num not in unknown and not any(_same_number(v, unit, kv, ku) for kv, ku in known):
            unknown.append(num)
    if unknown:
        out.append(f"材料に無い数字: {', '.join(unknown[:8])}。材料のとおりに直すか、書かない")
    text = _norm(plain_text(story))
    for source, n, why in ((pages_text, COPY_RUN, "出典の文の写し。自分の言葉で書く"),
                           (samples, SAMPLE_RUN, "手本の文の写し。この商品の話を書く")):
        run = _shared_run(text, _norm(source), n)
        if run:
            out.append(f"「{run[:40]}…」: {why}")
    return out


# ---------------------------------------------------------------- 材料

def _best_window(text, tokens, width=PAGE_CHARS):
    """文が続き、商品の語が集まっている所を切り出す (先頭から切るとメニューばかりになる)。"""
    text = re.sub(r"\s+", " ", text or "").strip()
    if len(text) <= width:
        return text

    def score(i):
        w = text[i:i + width]
        return w.count("。") + 3 * sum(min(w.count(t), 5) for t in tokens)
    return text[max(range(0, len(text) - width + 1, 150), key=lambda i: (score(i), -i)):][:width]


def read_pages(urls, tokens, fetch=None):
    """出典の本文を読む。[(url, 本文)]。開けないもの・同じ本文は飛ばす。"""
    import concurrent.futures as cf
    import source_pages
    fetch = fetch or source_pages.fetch_page
    urls = list(dict.fromkeys(urls))[:PAGE_MAX]
    if not urls:
        return []
    with cf.ThreadPoolExecutor(max_workers=6) as ex:
        got = list(ex.map(lambda u: fetch(u, timeout=PAGE_TIMEOUT), urls))
    out, seen = [], set()
    for url, page in zip(urls, got):
        body = _best_window(page.text, tokens) if page.status == "ok" else ""
        if body and body not in seen:
            seen.add(body)
            out.append((url, body))
    return out


def siblings(asin, title, articles_dir="data/articles", limit=SIBLING_MAX):
    """navi にある仲間を、商品名の珍しい語が重なる順に返す。[(名前, 特徴)]。"""
    import source_pages
    names = {}
    for path in Path(articles_dir).glob("*.json"):
        m = re.fullmatch(r"\d{4}-\d{2}-\d{2}-([A-Z0-9]{10})", path.stem)
        if not m or m.group(1) == asin:
            continue
        try:
            product = json.loads(path.read_text(encoding="utf-8")).get("product") or {}
        except (OSError, ValueError, AttributeError):
            continue
        if isinstance(product, dict) and product.get("name"):
            names[m.group(1)] = (str(product["name"]), product.get("features") or [])
    tokens = [t for t in source_pages.identity_tokens(title) if not t.isdigit()]
    weight = {}
    for t in tokens:
        df = sum(1 for n, _ in names.values() if t in n)
        if df:
            weight[t] = math.log((len(names) + 1) / df)
    # 商品名の頭の語 (「ベイブレード」「サンリオキャラクターズ」) は何のおもちゃかを表す。後ろに付く
    # コラボの語 (「サッカー日本代表」) の方が珍しくても、同じ種類のおもちゃを先に並べる。
    # メーカー名は種類を表さないので除く (商品名では「アガツマ(AGATSUMA)」のように読みが付く)
    heads = [t for t in weight if not re.search(r"\d", t) and not re.search(re.escape(t) + r"\s*[(（]", title)]
    if heads:
        weight[min(heads, key=title.find)] *= 2
    scored = [(sum(w for t, w in weight.items() if t in n), a) for a, (n, _) in names.items()]
    # 語が 1 つ重なるだけのよくある語 (「ブロック」など) では仲間としない
    scored = sorted((s for s in scored if s[0] >= 3.0), key=lambda s: (-s[0], s[1]))[:limit]
    return [(names[a][0], "／".join(str(f) for f in names[a][1])[:220]) for _, a in scored]


def _voices(asin, today):
    import build_jules_prompt as bjp
    lines = []
    d = bjp.voices_material(asin, today=today)
    for key, label in (("good", "良い点"), ("concerns", "気になる点"), ("age", "年齢の実感")):
        rows = d.get(key) if isinstance(d, dict) else None
        lines += [f"- {label}: {r['text']}" for r in rows or [] if isinstance(r, dict) and r.get("text")]
    try:
        exp = json.loads(Path(f"data/raw/per_asin/{asin}/experience.json").read_text(encoding="utf-8"))
        rows = exp.get("snippets") if isinstance(exp, dict) else None
        lines += [f"- 体験談: {r['text']}" for r in rows or [] if isinstance(r, dict) and r.get("text")]
    except (OSError, ValueError):
        pass
    return "\n".join(lines)[:4000]


def material(asin, urls, today=None, fetch=None):
    """書き手に渡す材料。{text, pages, thin, images}。"""
    import build_jules_prompt as bjp
    import source_pages
    item = bjp._amazon_item(asin)
    title = str(item.get("title") or "")
    tokens = source_pages.identity_tokens(title, (item.get("jan_code") or "",))
    pages = read_pages(urls, tokens, fetch=fetch)
    voices = _voices(asin, today)
    pages_text = "\n\n".join(f"## 出典 {u}\n{t}" for u, t in pages)
    blocks = [f"商品名: {title}", "特徴:\n" + "\n".join(f"- {f}" for f in item.get("features") or [])]
    blocks += [pages_text] if pages_text else []
    blocks += ["## 購入者の声・体験談 (言い換えて使う)\n" + voices] if voices else []
    sib = siblings(asin, title)
    if sib:
        blocks.append("## navi にある仲間\n" + "\n".join(f"- {n}: {f}" for n, f in sib))
    return {"text": "\n\n".join(blocks), "pages": pages_text,
            "thin": sum(len(t) for _, t in pages) + len(voices) < THIN_CHARS,
            "images": [str(u) for u in item.get("images") or [] if str(u).startswith("https://")][:IMAGE_MAX]}


def save_images(urls, folder, opener=None):
    """商品の写真を folder に保存してパスを返す。取れないものは飛ばす (写真は補助)。"""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob("*.img*"):
        old.unlink()  # 前の商品の写真を読ませない
    out = []
    for i, url in enumerate(urls, 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with (opener or urllib.request.urlopen)(req, timeout=10) as r:
                raw = r.read(IMAGE_MAX_BYTES + 1)
        except Exception:  # noqa: BLE001,S112
            continue
        ext = ".jpg" if raw[:2] == b"\xff\xd8" else ".png" if raw[:4] == b"\x89PNG" else ""
        if ext and len(raw) <= IMAGE_MAX_BYTES:
            path = folder / f"{i:02d}.img{ext}"
            path.write_bytes(raw)
            out.append(str(path.resolve()))
    return out


# ---------------------------------------------------------------- 依頼文

def load_guide(story_dir=STORY_DIR):
    """(書き方の決まり, 薄い材料のときの足し書き, 手本の全文)。無ければ None。"""
    root = Path(story_dir)
    try:
        rule = (root / RULE_FILE).read_text(encoding="utf-8")
        thin = (root / THIN_FILE).read_text(encoding="utf-8")
    except OSError:
        return None
    samples = [p.read_text(encoding="utf-8") for p in sorted((root / "examples").glob("*.md"))]
    return (rule, thin, "\n\n".join(f"===== 手本 {i} =====\n{s}" for i, s in enumerate(samples, 1))) if samples else None


def build_prompt(guide, mat):
    rule, thin, samples = guide
    head = rule + ("\n\n" + thin if mat["thin"] else "")
    return "\n\n".join([head, samples, "===== 材料 =====", mat["text"]])


def instruction(image_paths):
    """article_writer.write に渡す「プロンプトを読んで…」の続き。"""
    text = ("write one article body in Japanese Markdown (first line is '# 題'). Output only the article, "
            "with no preface and no code fence. You cannot create files and have no web access.")
    if image_paths:
        text += (" Before writing, open every product photo with read_file and look at it: "
                 + ", ".join(image_paths) + ".")
    return text


# ---------------------------------------------------------------- 表示

def to_markdown(story, product_name):
    """ページに出す Markdown。H2 の頭に、ほかの H2 と同じ形で商品名を付ける。"""
    out = []
    for sec in story.get("sections") or []:
        out.append(f"## <small>{product_name}{sec.get('joiner') or 'の'}</small>{sec.get('emoji') or ''} {sec['heading']}")
        out.append(sec.get("body") or "")
        for sub in sec.get("subsections") or []:
            out += [f"### {sub['heading']}", sub.get("body") or ""]
    return "\n\n".join(x for x in out if x)


