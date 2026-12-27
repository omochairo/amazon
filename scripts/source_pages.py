"""出典候補のページを取得し、リンク切れの判定と短い抜粋を作る (navi-brain#117)。

使い道は 2 つ:

- リンク切れの記録 (check_third_party_links.py): 事前収集の候補 URL を 1 回ずつ開き、
  ``third_party_sources.json`` の各行に ``link`` を書く。生成前の判定
  (score_per_asin_info) は ``dead`` の候補を数えない。
- 抜粋 (build_jules_prompt の sources 注記): 03 がプロンプトを組むときに候補を開き、
  商品名・型番の語の周りを短く切り出して Jules に渡す。Jules の閲覧ツールで開けない
  ページでも、抜粋を根拠に採用できるようにする (不合格の型 B)。

**dead にするのは確実なときだけ。** HTTP 404 / 410 と、ホスト名が引けない (DNS) ときだけ。
403・5xx・タイムアウト・接続断は ``unknown`` (取得元の IP や混み具合で変わる。Actions の
共有 IP は 403 を返されやすい)。unknown は数え続ける。段階 0 の測定では、合格記事が
実際に参照した候補 URL のうち「取得できなかった」のは 3% で、それをさらに 404/DNS に
絞っている。

**本文は repo に残さない。** public リポジトリなので、第三者のページ本文・抜粋は commit
しない。``link`` に書くのは状態と HTTP コードと日付だけ。抜粋はプロンプトにだけ入れる。
"""

from __future__ import annotations

import html
import re
import socket
import urllib.error
import urllib.request
import zlib
from dataclasses import dataclass
from html.parser import HTMLParser

try:
    import source_sites
except ImportError:  # scripts.source_pages として読まれたとき
    from scripts import source_sites

_UA = (
    "Mozilla/5.0 (compatible; omochairo-source-check/1.0; "
    "+https://navi.omcha.jp/)"
)
_SCRIPT_RE = re.compile(r"<(script|style|noscript|template)[^>]*>.*?</\1>", re.DOTALL | re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
# 本文に NUL などの制御文字が 1 つでもあると、書き手 (agy) の read_file がプロンプト全体をバイナリと
# 見なして読めず、記事が書けない (2026-12-07〜12-25 に 4 商品)。改行・タブは _WS_RE が空白にする
CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
# DNS で引けない (requests は NameResolutionError / getaddrinfo の文言で包む)
_DNS_FAIL_RE = re.compile(
    r"NameResolutionError|Name or service not known|getaddrinfo failed|"
    r"nodename nor servname|No address associated|Temporary failure in name resolution",
    re.IGNORECASE,
)
# Temporary failure は一時的な DNS 障害なので dead にしない
_DNS_TEMPORARY_RE = re.compile(r"Temporary failure in name resolution", re.IGNORECASE)

DEAD_HTTP = (404, 410)
# 名前が存在しない: EAI_NONAME (Linux -2 / macOS 8) と Windows の WSAHOST_NOT_FOUND (11001)
_DNS_NOT_FOUND_ERRNOS = {getattr(socket, "EAI_NONAME", -2), 11001}
MAX_BYTES = 1_500_000


@dataclass
class Page:
    status: str          # "ok" / "dead" / "unknown"
    http: int | None     # HTTP ステータス (取れなかったら None)
    text: str = ""       # タグを剥がした本文 (ok のときだけ)
    reason: str = ""     # unknown / dead の理由 (例外名など)
    shop: bool = False   # 通販・卸の商品ページらしい (looks_like_shop。ok のときだけ)
    blocks: tuple = ()   # 段落ごとの本文 (text_blocks。書き手の材料の切り出し用。ok のときだけ)


# 通販・卸の商品ページらしさ (navi-brain#170 E1)。ホストの一覧 (score_per_asin_info の
# _CANDIDATE_SHOP_HOSTS) では海外の玩具店・海外向けの日本商品の通販・卸が追いつかないので、
# ページの中身で見る。カートのボタンの文言は、文中の「カートに入れる前に」「カゴに入れるのも」を
# 外すため、直後に助詞などが続くものは数えない。
_CART_WORDS = (
    r"カートに入れる|カートへ入れる|カートに追加|カートへ追加|買い物かごに入れる|買い物カゴに入れる|"
    r"かごに入れる|カゴに入れる|カートへ進む|"
    r"Add to cart|Add to basket|Add to bag|In den Warenkorb|Dodaj do koszyka|Do koszyka|"
    r"Ajouter au panier|Aggiungi al carrello|A[ñn]adir al carrito|In winkelwagen|"
    r"加入购物车|加入購物車|장바구니\s?(?:담기|에\s?담기|추가)")
# 直後が助詞・「こと」「遊び」「だけ」・句読点なら記事の文 (「かごに入れる遊び」「カートに入れる前に」)
_CART_BUTTON_RE = re.compile(r"(?:" + _CART_WORDS + r")(?![前のとまでにはたらこ遊だ。、])", re.IGNORECASE)
# <input value="カートに入れる"> や <img alt="買い物かごに入れる"> は本文化で消えるので HTML から見る
_CART_ATTR_RE = re.compile(r"""(?:value|alt|aria-label)=["'](?:""" + _CART_WORDS + r""")["']""", re.IGNORECASE)
_PRICE_RE = re.compile(
    r"[¥￥£]\s?\d[\d,]*|\d[\d,]*\s?円|(?:US)?\$\s?\d+(?:[.,]\d{2})?|€\s?\d|"
    r"\d+(?:[.,]\d{2})?\s?(?:€|zł|PLN|EUR|USD|GBP)")
_OG_PRODUCT_RE = re.compile(
    r"""property=["']og:type["'][^>]*content=["']product["']|content=["']product["'][^>]*property=["']og:type["']""",
    re.IGNORECASE)
_OFFER_RE = re.compile(r'"@type"\s*:\s*"Offer"', re.IGNORECASE)
_PRICE_META_RE = re.compile(
    r"""<meta[^>]+property=["']product:price:amount["'][^>]*content=["'][^"']+|"""
    r"""<meta[^>]+content=["'][^"']+["'][^>]*property=["']product:price:amount["']""",
    re.IGNORECASE)


def looks_like_shop(raw_html: str, text: str) -> bool:
    """通販・卸の商品ページか。

    - 本文にカートのボタンの文言があり、価格の表示か商品のメタ (og:type=product・schema.org の Offer) がある
    - または、販売価格のメタ (product:price:amount。Shopify などが出す) がある
    - または、og:type=product と Offer の両方がある (カートを JS で描くページ)

    2026-11-18 の測定: 既存記事 321 本の出典 711 ページで、第三者の記事を通販とした誤りは
    sakura-checker.jp (Amazon のカートの部品を載せている) の 2 ページだけ。メーカー公式でも
    カートのある直販の商品ページは通販に入る (販売ページは非販売の出典にならない)。
    og:type=product だけ・Offer だけはメーカーの製品紹介や個人ブログのレビューにもあるので数えない。
    """
    raw_html = raw_html or ""
    if _PRICE_META_RE.search(raw_html):
        return True
    og = bool(_OG_PRODUCT_RE.search(raw_html))
    offer = bool(_OFFER_RE.search(raw_html))
    if og and offer:
        return True
    if _CART_BUTTON_RE.search(text or "") or _CART_ATTR_RE.search(raw_html):
        return bool(_PRICE_RE.search(text or "") or og or offer)
    return False


def html_to_text(raw: str) -> str:
    raw = _SCRIPT_RE.sub(" ", raw)
    text = _TAG_RE.sub(" ", raw)
    return _WS_RE.sub(" ", CTRL_RE.sub(" ", html.unescape(text))).strip()


# ---------------------------------------------------------------- 書き手の材料 (段落の切り出し)
# excerpt() の 140 字は「その商品のページか」を確かめるためのもので、書き手の材料には短すぎる
# (navi-brain#287)。こちらは HTML の段落を保ったまま読み、商品名・型番のある段落から続きを取る。
_BLOCK_TAGS = {
    "p", "div", "li", "ul", "ol", "dl", "dt", "dd", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "td",
    "th", "table", "section", "article", "blockquote", "figure", "figcaption", "main", "body", "title",
}
# 中身ごと読まないタグ。form は入れない (ページ全体を form で囲むサイトがある)
_SKIP_TAGS = {"script", "style", "noscript", "template", "nav", "footer", "aside", "select",
              "button", "svg", "iframe", "title"}
_MAX_LINK_SHARE = 0.5


class _BlockParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.skip, self.buf, self.out = [], [], []
        self.in_link = False
        self.link_chars = self.level = 0

    def flush(self):
        text = _WS_RE.sub(" ", CTRL_RE.sub(" ", "".join(self.buf))).strip()
        # 大半がリンクの段落はメニュー・関連記事の一覧。見出しは話の切れ目なのでリンクでも残す
        if text and (self.level or self.link_chars <= len(text) * _MAX_LINK_SHARE):
            self.out.append((text, self.level))
        self.buf, self.link_chars = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP_TAGS:
            if not self.skip:
                self.flush()
            self.skip.append(tag)
        if self.skip:  # 読み飛ばす中の閉じ忘れが本文に漏れないようにする
            return
        if tag == "a":
            self.in_link = True
        elif tag == "br":
            self.buf.append(" ")
        elif tag in _BLOCK_TAGS:
            self.flush()
            if len(tag) == 2 and tag[0] == "h" and tag[1].isdigit():
                self.level = int(tag[1])

    def handle_endtag(self, tag):
        if self.skip:
            if tag in self.skip:
                while self.skip.pop() != tag:
                    pass
            return
        if tag == "a":
            self.in_link = False
        elif tag in _BLOCK_TAGS:
            self.flush()
            if len(tag) == 2 and tag[0] == "h" and tag[1].isdigit():
                self.level = 0

    def handle_data(self, data):
        if self.skip:
            return
        self.buf.append(data)
        if self.in_link:
            self.link_chars += len(data.strip())


def text_blocks(raw_html: str) -> tuple:
    """HTML を (段落の文, 見出しの深さ。見出しでなければ 0) の並びにする。メニュー類は落とす。"""
    parser = _BlockParser()
    try:
        parser.feed(raw_html or "")
        parser.close()
        parser.flush()
    except Exception:  # noqa: BLE001 — 壊れた HTML は材料無し (抜粋は別の経路で作る)
        return ()
    return _join_wrapped(parser.out)


# 公式ページは 1 文を行ごとの <p> に折り返すことがある。ひらがな・読点で終わる段落は次とつなぐ
_WRAPPED_RE = re.compile(r"(?<!です)(?<!ます)[ぁ-ん、]$")


def _join_wrapped(blocks: list) -> tuple:
    out: list = []
    for text, level in blocks:
        if (out and not level and not out[-1][1] and len(out[-1][0]) >= 10 and _WRAPPED_RE.search(out[-1][0])
                and not _STOP_RE.search(out[-1][0])):
            out[-1] = (out[-1][0] + text, 0)
        else:
            out.append((text, level))
    return tuple(out)


# ここから後ろは別の記事・別の商品の一覧
_STOP_RE = re.compile(
    r"関連(?:記事|商品|情報|サイト)|あわせて読みたい|合わせて読みたい|こちらもおすすめ|人気(?:記事|コンテンツ|商品)|"
    r"最近の(?:投稿|記事|チェック)|この記事を書いた|ランキング|他の.{0,12}(?:商品|記事)|コメントを(?:残す|書く)|"
    r"Related (?:Products|Posts|Articles)|Trend Ranking|Popular Items|You (?:may|might) also|Customers also", re.IGNORECASE)
# 商品の話でない文 (注意書き・権利表記・サイトや店の案内)。取扱説明書の注意を増やさない
_NOISE_RE = re.compile(
    r"^[※＊*]|©|All Rights Reserved|Copyright|登録商標|アフィリエイト|Cookie|クッキー|プライバシー|利用規約|"
    r"誤飲|窒息|おやめください|しないでください|ご注意ください|JavaScript|ご同意|任意のサービス|ウェブサイトの(?:安全|安定)|"
    r"価格比較|ホーム\s?[>＞]|クリップ|この記事はどうだった", re.IGNORECASE)
# 値段・在庫・通販の文。値段は凍った数字になるので材料にしない (出典の抜き出しは仕様と中身だけ)
_COMMERCE_RE = re.compile(
    r"[¥￥$€£]\s?\d|\d\s?円|送料|返品|お支払|代金引換|当店|ご注文|発送|在庫|クーポン|ポイント\d|お届け|"
    r"ラッピング|抽選|予約受付|税込|買い物かご|会員|店頭|お問い合わせ|お気軽に|定休|pricing|worth|valued|forecast|retail price|market reading|shipping|deliver(?:y|ies)", re.IGNORECASE)
_SENTENCE_RE = re.compile(r".+?(?:[。！？]+[」』）)]*|[.!?](?=\s|$)|$)")
_SENTENCE_END_RE = re.compile(r"[。！？]|[.!?](?:\s|$)")
# 型番 (AOTP-49・BX-55)。同じ頭で番号が違うものは同じシリーズの別の商品
_CODE_RE = re.compile(r"(?<![A-Za-z0-9])([A-Za-z]{2,6})-?(\d{2,5})(?![0-9])")
_SETNO_RE = re.compile(r"(?<![0-9,.¥￥$])(\d{5})(?![0-9,.]|\s?円)")
_MATERIAL_MIN_BLOCK = 12  # 公式ページは 1 行ずつの <p> で文を折り返すことがある
_MATERIAL_MAX_GAP = 6  # 文でない段落 (表・一覧) がこれだけ続いたら話の切れ目
_MATERIAL_REACH = 15  # 商品名の段落からこれだけ読んでも文が無ければ、その起点は使わない
_YEAR_TOKEN_RE = re.compile(r"(?:19|20)\d{2}年?")


def _has(token: str, text: str) -> bool:
    """段落に語があるか。英数字の型番は境界を見る (SS-12 は SS-120 に当てない)。"""
    if token.isascii():
        return bool(re.search(r"(?<![A-Za-z0-9])" + re.escape(token) + r"(?![A-Za-z0-9])", text, re.IGNORECASE))
    return token in text


def _other_model(text: str, tokens: list[str]) -> bool:
    """この商品の型番が無く、同じ形の別の型番がある段落か。"""
    codes = [t for t in tokens if any(c.isdigit() for c in t) and not _YEAR_TOKEN_RE.fullmatch(t)]
    if any(_has(t, text) for t in codes):
        return False
    for t in codes:
        m = _CODE_RE.fullmatch(t)
        if m and any(x.group(1).upper() == m.group(1).upper() for x in _CODE_RE.finditer(text)):
            return True
        if t.isdigit() and len(t) == 5 and _SETNO_RE.search(text):
            return True
    return False


def _sentences(text: str) -> list[tuple[str, str]]:
    """段落を (文, 重複を見る鍵) にする。文でない段落・注意書き・通販の文は落とす。"""
    if len(text) < _MATERIAL_MIN_BLOCK or not _SENTENCE_END_RE.search(text):
        return []
    out = []
    for m in _SENTENCE_RE.finditer(text):
        sentence = m.group(0).strip()
        # 「...」で終わるのは一覧の切れ端
        if (len(sentence) < 8 or sentence.endswith(("...", "…"))
                or _NOISE_RE.search(sentence) or _COMMERCE_RE.search(sentence)):
            continue
        out.append((sentence, re.sub(r"\s+", "", sentence)))
    return out


def material(blocks, tokens: list[str], anchors, limit: int, seen: set | None = None) -> str:
    """段落の並びから、この商品の話の部分を limit 字まで取り出す。無ければ ""。

    anchors は商品に固有の語 (型番・固有の名前)。それが出る段落から下を読み、別の商品の型番・
    固有の語の無い見出し・関連記事の一覧で止める。seen は取り終えた文で、同じ文 (公式説明の
    転載・一覧の繰り返し) は 2 回渡さない。
    """
    blocks = list(blocks or ())
    anchors = [a for a in anchors or () if a]
    # 「AOTP」のように別の固有の語の一部でしかない語は、同じシリーズの別の商品にも当たる
    anchors = [a for a in anchors if not any(a != b and a in b for b in anchors)]
    if not anchors or limit < _MATERIAL_MIN_BLOCK:
        return ""
    seen = set() if seen is None else seen

    def walk(start):
        got, gap = [], 0
        top = blocks[start][1]
        for i in range(start, len(blocks)):
            text, level = blocks[i]
            named = any(_has(a, text) for a in anchors)
            if i > start:
                if not got and i - start >= _MATERIAL_REACH:
                    break
                if len(text) < 60 and _STOP_RE.search(text):
                    break
                # 別の型番の見出しは、まだ文を取れていなくてもそこで終わる
                if level and not named and (_other_model(text, tokens) or (got and level <= max(top, 3))):
                    break
            if _other_model(text, tokens):
                break
            sentences = [] if level else _sentences(text)  # 見出しは切れ目で、材料にはしない
            if not sentences:
                gap += 1
                if got and gap >= _MATERIAL_MAX_GAP:
                    break
                continue
            gap = 0
            got.extend((i, n, sentence, key, named) for n, (sentence, key) in enumerate(sentences))
            if sum(len(g[2]) for g in got) >= limit:
                break
        return got

    starts = [i for i, (t, _) in enumerate(blocks) if any(_has(a, t) for a in anchors)]
    candidates = [walk(i) for i in starts[:_MAX_OCCURRENCES]]

    def score(got):
        chars = sum(len(g[2]) for g in got)
        return (min(chars, limit) + 100 * sum(1 for g in got if g[4] and g[1] == 0), -got[0][0])

    picked, keys, size = [], set(), 0
    for got in sorted((c for c in candidates if c), key=score, reverse=True):
        for i, n, sentence, key, _ in got:
            if key in seen or key in keys:
                continue
            if size + len(sentence) > limit:
                break  # 長い文を飛ばして後ろの短い文だけ拾うと意味が変わる
            keys.add(key)
            picked.append((i, n, sentence))
            size += len(sentence) + 1
    seen.update(keys)
    return " ".join(g[2] for g in sorted(picked))


def classify_exception(exc: BaseException) -> str:
    """取得の例外を dead / unknown に分ける。DNS で引けないときだけ dead。"""
    reason = getattr(exc, "reason", None)
    if isinstance(reason, socket.gaierror):
        # 「その名前は無い」と言い切るものだけ dead。EAI_AGAIN (一時障害) やその他は unknown。
        # DNS 全体の障害で一斉に dead になるのは check_third_party_links が別に止める
        return "dead" if reason.errno in _DNS_NOT_FOUND_ERRNOS else "unknown"
    msg = f"{type(exc).__name__}: {exc} {reason or ''}"
    if _DNS_FAIL_RE.search(msg) and not _DNS_TEMPORARY_RE.search(msg):
        return "dead"
    return "unknown"


_CHARSET_RE = re.compile(rb"""<meta[^>]+charset=["']?([A-Za-z0-9_\-]+)""", re.IGNORECASE)


def _decode(raw: bytes, header_charset: str | None) -> str:
    enc = header_charset
    if not enc:
        m = _CHARSET_RE.search(raw[:4096])
        enc = m.group(1).decode("ascii", "ignore") if m else "utf-8"
    try:
        return raw.decode(enc, "replace")
    except LookupError:
        return raw.decode("utf-8", "replace")


def _redirected_to_shop(url: str, final_url: str) -> bool:
    """短縮 URL などの転送先が、通販サイトか。

    候補の URL の host だけでは分からない (2026-12-27: yahoo.jp の短縮 URL が Yahoo!ショッピングの
    検索結果へ飛び、非販売の出典として通った)。
    """
    host = source_sites.host_of(final_url)
    if not host or host == source_sites.host_of(url):
        return False
    return source_sites.is_retail(host) or source_sites.registered_domain(host).split(".")[0] == "amazon"


def fetch_page(url: str, timeout: float = 8.0) -> Page:
    """URL を 1 回開く。例外は投げない。

    標準ライブラリだけで書く: 03-invoke-jules は pip install をしないジョブで呼ぶため。
    """
    try:
        req = urllib.request.Request(
            url, headers={"User-Agent": _UA, "Accept-Language": "ja,en;q=0.5"})
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 — 収集済みの候補 URL
            code = getattr(r, "status", None) or r.getcode()
            ct = (r.headers.get("Content-Type") or "").lower()
            if ct and "html" not in ct and "text" not in ct:
                return Page("ok", code)
            raw = r.read(MAX_BYTES)
            if (r.headers.get("Content-Encoding") or "").lower() == "gzip":
                # MAX_BYTES で切れた gzip も、読めたところまで展開する
                raw = zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(raw)
            body = _decode(raw, r.headers.get_content_charset())
            text = html_to_text(body)
            shop = looks_like_shop(body, text) or _redirected_to_shop(url, r.geturl())
            return Page("ok", code, text, shop=shop, blocks=text_blocks(body))
    except urllib.error.HTTPError as e:
        return Page("dead" if e.code in DEAD_HTTP else "unknown", e.code)
    except Exception as e:  # noqa: BLE001 — 取得の失敗はすべて状態に倒す
        return Page(classify_exception(e), None, reason=type(e).__name__)


# Amazon の商品名に多い SEO 語 (段階 0: これが混ざると語の一致率が下がる)。抜粋の起点にしない
_STOP_TOKENS = {
    "おもちゃ", "オモチャ", "知育玩具", "知育", "玩具", "プレゼント", "ギフト", "クリスマス",
    "誕生日", "室内遊び", "まとめ買い", "セット", "男の子", "女の子", "子供", "子ども",
    "こども", "キッズ", "ベビー", "対象年齢", "人気", "おすすめ", "送料無料", "正規品",
    "日本語説明書", "新品", "公式", "以上", "向け", "歳から", "サイズ", "カラー", "タイプ",
    "モデル", "シリーズ", "入学祝い", "出産祝い", "クリスマスプレゼント", "誕生日プレゼント",
}
_JAN_RE = re.compile(r"(?<!\d)(?:45|49)\d{11}(?!\d)")
# 英字と数字が混ざった型番 (例: 33506 は数字だけなので別に拾う、BRIO-33506、TRC-013204)
_MODEL_RE = re.compile(r"(?<![A-Za-z0-9])(?=[A-Za-z0-9\-]*\d)[A-Za-z0-9][A-Za-z0-9\-]{3,}(?![A-Za-z0-9])")
_DIGITS_RE = re.compile(r"(?<!\d)\d{5,8}(?!\d)")
_WORD_RE = re.compile(r"[ァ-ヴー]{3,}|[一-龥々]{2,}[ァ-ヴー一-龥々]*|[A-Za-z][A-Za-z'&]{3,}")


def identity_tokens(title: str, extra: tuple[str, ...] = ()) -> list[str]:
    """商品名から、本文で商品を指していそうな語を強い順に返す (型番・JAN → 語)。"""
    title = title or ""
    out: list[str] = []

    def add(t: str) -> None:
        t = t.strip("-")
        if len(t) >= 2 and t not in out and t not in _STOP_TOKENS:
            out.append(t)

    for t in extra:
        if t:
            add(str(t))
    for m in _JAN_RE.findall(title):
        add(m)
    for m in _MODEL_RE.findall(title):
        if not m.isalpha():
            add(m)
    for m in _DIGITS_RE.findall(title):
        add(m)
    words = [w for w in _WORD_RE.findall(title) if w not in _STOP_TOKENS]
    # 長い語ほど商品固有 (ブランド名・通称) のことが多い。先頭 (ブランド) は残す
    head = words[:1]
    rest = sorted(words[1:], key=len, reverse=True)
    for w in head + rest:
        add(w)
    return out[:8]


_HEAD_SKIP = 300  # 先頭 (title・メニュー) は、本文に別の出現があれば抜粋の起点にしない
_MAX_OCCURRENCES = 30


def excerpt(text: str, tokens: list[str], width: int = 70, limit: int = 140) -> tuple[str, list[str]]:
    """本文から、商品の語がいちばん集まっている箇所の前後を切り出す。(抜粋, 本文に出た語)。

    語が 1 つも出なければ ("", [])。抜粋は limit 字以内 (public でないプロンプトに入れる
    だけだが、第三者の文章なので長く写さない)。ページ先頭の title・メニューは、本文に
    別の出現があれば使わない (先頭だと「MENU おすすめ…」のようなナビが抜粋になる)。
    """
    if not text:
        return "", []
    hits = [t for t in tokens if t in text]
    if not hits:
        return "", []
    positions = []
    for t in hits:
        start = 0
        for _ in range(_MAX_OCCURRENCES):
            p = text.find(t, start)
            if p < 0:
                break
            positions.append((p, t))
            start = p + len(t)
    body = [x for x in positions if x[0] >= _HEAD_SKIP] or positions

    def score(pt):
        p, t = pt
        window = text[max(0, p - width): p + len(t) + width]
        return (sum(1 for h in hits if h in window), -p)

    pos, tok = max(body, key=score)
    start = max(0, pos - width)
    end = min(len(text), pos + len(tok) + width)
    snip = text[start:end].strip()
    if len(snip) > limit:
        snip = snip[:limit]
    return ("…" if start > 0 else "") + snip + ("…" if end < len(text) else ""), hits


# 商品名に出るが、その商品を指すとは言えない分類語 (一致しても「商品を確かめた」にしない)
_GENERIC_TOKENS = {
    "カードゲーム", "ボードゲーム", "パズル", "知育パズル", "ジグソーパズル", "ブロック", "ぬいぐるみ",
    "英語", "絵本", "図鑑", "モンテッソーリ", "論理的思考力", "プログラミング", "ミニカー",
    "Games", "Game", "Time", "Toys", "Toy", "Kids", "Baby", "Puzzle", "Block", "Blocks",
}


def strong_match(hits: list[str]) -> bool:
    """本文の一致が「この商品の話」と言える強さか。

    型番・JAN (数字を含む語) か、分類語でない 6 字以上の語 (ブランド名・商品の通称) が
    出たとき、または分類語を除いて 3 語以上出たとき。段階 0 の測定で、語 1 つの一致は
    別の商品のページ (型 C) でもよく起きる。
    """
    specific = [h for h in hits if h not in _GENERIC_TOKENS]
    if any(any(c.isdigit() for c in h) for h in specific):
        return True
    if any(len(h) >= 6 for h in specific):
        return True
    return len(set(specific)) >= 3
