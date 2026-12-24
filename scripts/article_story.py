"""記事の「読み物の本文」(story) を表示・検査する部品 (navi-brain#287)。

本文 (narrative) は、節の見出しも運びも全記事で同じ。story は、その商品で知りたいことの答えから
始まる本文で、記事 JSON の ``story`` に入る。ある記事では build_post が narrative の代わりに出す。
無い記事の表示は変わらない。書くのは人か Claude (自動の生成はここには無い)。

出す場所は 2 つに分かれる (post.md.j2)。最初の 1 節は価格の欄のとなり、残りは価格の欄と画像の後。
だから最初の節には、検索した人がいちばん知りたいことの答えを短く書く。

    {"title": "…", "sections": [
        {"joiner": "の", "emoji": "🎮", "heading": "遊び方：3回たたくと玉が落ちる",
         "body": "markdown", "subsections": [{"heading": "…", "body": "markdown"}]}]}

H2 は「商品名 + の/は/と + 絵文字 + 話題：この商品の答え」(K 2026-12-23)。商品名は表示のときに
``product.name`` を付けるので、JSON には持たない (ほかの H2 と同じ名前になる)。
"""
from __future__ import annotations

import re

H2_RANGE = (2, 7)
HEADING_MAX = 45
BODY_CHARS = (300, 3200)

# 全記事で同じになる見出し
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
# 値段・在庫は毎日変わる。書いてよいのは、いつの値か (○年○月○日時点) を同じ節に書いたときだけ
PRICE_RE = re.compile(
    r"[0-9０-９][0-9０-９,，]*\s*円(?!玉|形|盤|柱|筒|周)|[￥¥]\s*[0-9０-９]|最安|在庫|セール中|割引|発売予定")
DATED_RE = re.compile(r"20\d\d年\d{1,2}月\d{1,2}日(?:の)?時点")
# 本文のリンク。自分のサイト (navi の中と omcha.jp) だけ
LINK_RE = re.compile(r"\]\(([^)]*)\)")
OWN_LINKS = ("/products/", "https://omcha.jp/")
TAG_RE = re.compile(r"<[A-Za-z/!]|\{\{|\{%")
ASIN_RE = re.compile(r"\bB0[A-Z0-9]{8}\b")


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
    for sec in sections:
        texts = [t for part in [sec] + (sec.get("subsections") or [])
                 for t in (part.get("heading") or "", part.get("body") or "")]
        m = PRICE_RE.search("\n".join(texts))
        if m and not DATED_RE.search("\n".join(texts)):
            out.append(f"「{m.group(0)}」: 値段・在庫は毎日変わる。同じ節に「○年○月○日時点」と書く")
    for m in LINK_RE.finditer(text):
        if not m.group(1).startswith(OWN_LINKS):
            out.append(f"リンク {m.group(1)[:60]}: 本文からは自分のサイトにだけつなぐ (出典は sources に書く)")
    for rx, why in ((BACKSTAGE_RE, "書き手の裏方の言葉。読者に向けた文にするか、書かない"),
                    (FIRST_PERSON_RE, "自分で遊んだという書き方。だれかの記録として書く"),
                    (TAG_RE, "HTML・テンプレートの記号は書かない"),
                    (ASIN_RE, "商品コードは書かない")):
        for m in list(rx.finditer(text))[:3]:
            around = text[max(0, m.start() - 12):m.end() + 12].replace("\n", " ")
            out.append(f"「…{around}…」: {why}")
    return out


def to_markdown(story, product_name):
    """ページに出す Markdown。H2 の頭に、ほかの H2 と同じ形で商品名を付ける。"""
    out = []
    for sec in story.get("sections") or []:
        out.append(f"## <small>{product_name}{sec.get('joiner') or 'の'}</small>{sec.get('emoji') or ''} {sec['heading']}")
        out.append(sec.get("body") or "")
        for sub in sec.get("subsections") or []:
            out += [f"### {sub['heading']}", sub.get("body") or ""]
    return "\n\n".join(x for x in out if x)
