"""ジャンル不一致検査ゲート (#2823)。

fetch_amazon.py (取得時ゲート) と scripts/audit_genre_mismatch.py
(既掲載記事の棚卸し) の両方から import される共有モジュール。

per_asin snapshot / search 応答の browse_nodes ([{id, name, root}]) から、
商品が知育玩具メディア (navi.omcha.jp) の対象ジャンルかどうかを判定する。
"""

import re

# 対象ジャンルとみなす root カテゴリ (ancestor チェーン最上位の displayName)。
ALLOWED_ROOTS = {"おもちゃ", "ベビー＆マタニティ", "ベビー&マタニティ"}

# 汎用ストア/プロモノード。実カテゴリではなく販促用の疑似ノードで、
# 手芸用品などの非おもちゃ商品にも付与される (実測: Clover 糸通しが
# 「おもちゃ ストア」を保持)。判定から除外しないと誤 pass する。
# 8184989051=おもちゃ ストア / 5830559051=Toys - AmazonGlobal free shipping /
# 2154250051=キッズのためのお誕生日ストア
STORE_NODE_IDS = {"8184989051", "5830559051", "2154250051"}

# root は ALLOWED_ROOTS 外だが、実態が知育玩具であるノード (2026-07-16 の
# 全量棚卸しで誤検知と確認したものを昇格)。root だけ見るとホビー/文房具/楽器に
# 属するが、商品としては当サイトの対象。
ALLOWED_NODE_IDS = {
    "2189574051": "ミニカー・ダイキャストカー(ホビー)",
    "2189356051": "フィギュア・コレクタードール(ホビー)",
    "14616501051": "キット(ホビー)",
    "3429044051": "カリンバ(楽器・音響機器)",
    "89393051": "工作用品(文房具・オフィス用品)",
    "4095902051": "学習帳・練習帳(文房具・オフィス用品)",
    "16391847051": "授業記録・レッスンブック(文房具・オフィス用品)",
}

# ノード単位では救えない個別の誤検知。対象ノードを非おもちゃ商品と共有して
# いるため ALLOWED_NODE_IDS に入れると誤 pass が増える場合にのみ使う。
ALLOWED_ASINS = {
    # 10532098051「置物・オブジェ」を、削除対象の B0G4WCS2XX (おみやげキャップ)
    # と共有している。
    "B0GC4MQL8N": "りぶはあと ぬいぐるみマスコット はむにぎり",
    # 3054990051「手芸キット」は大人向け裁縫道具も含む。同ノードを理由に
    # blocklist 済みの B07TL3JZGH (清原 ループ返し) があり、ノード許可すると
    # 2026-07-12 の手芸用品 cleanup を無効化してしまう。
    "B096TWPGWV": "サンフェルト 子ども手芸キット ゆめいろマスコット",
    # 2026-10-08 の棚卸し (#9155) で子ども向けの遊び道具と確認したもの。
    # ノード (カードメーキングキット / ホームストア / 室内用トランポリン / クレヨン)
    # は大人向け商品と共有しているのでノード許可にはしない。
    "B0FTFDRP62": "ギンポー pocoPOKKE はじめてのダンボール工作キット",
    "B089Y3VR2Q": "ホームテイスト 積み木クッション BLOCCHI",
    "B0BJK8DGPG": "ケラッタ トランポリン クッション FUN FUN JUMPER (こども用)",
    "B082HX5B97": "Shuttle Art クレヨン 32色 水で落とせる",
}


# browse_nodes では「おもちゃ」に入るが、知育玩具ではない商品の名前 (navi-brain#166 F14)。
# 楽天のおもちゃランキングで Amazon と結べない品の半分がサンリオのマスコットホルダーで、
# Amazon でも「おもちゃ > ぬいぐるみ」に入るので classify_genre では落ちない。
# 「マスコット」だけで外すと ALLOWED_ASINS の「ぬいぐるみマスコット はむにぎり」など
# 対象の品まで巻き込むので、商品の種類を表す語だけにする。K の決定 (2026-11-21)。
NON_TARGET_TITLE_RE = re.compile(r"マスコット\s*ホルダー")


# 境界の知育絵本 (#3311 段階 2)。布の絵本はおもちゃとして作られ、売られている
# (実カテゴリが「ダンプポーチ・バッグ」などホビー側だけのことがあり、root では落ちる。
# 2026-12-14 の全スナップショットで 2 件)。紙の絵本 (root「本」) は段階 3 なので、
# 布・ソフト素材とはっきり分かる名前だけにする。布絵本を「作る」材料・キットは
# 大人の手芸なので外す。
BOUNDARY_BOOK_TITLE_RE = re.compile(
    r"布絵本|布えほん|ぬのえほん|布のえほん|布の絵本|ソフト絵本|ビジーブック|クワイエットブック")
# 「ハンドメイド」「無毒生地」は完成品の布絵本にも付く (2026-12-14 の全件で 3 件) ので入れない
BOUNDARY_BOOK_EXCLUDE_RE = re.compile(r"キット|材料|型紙|作り方|手芸用")


def is_boundary_book_title(title) -> bool:
    """商品名が境界の知育絵本 (布の絵本) を指すか。作る側の材料・キットは False。"""
    return (isinstance(title, str) and bool(BOUNDARY_BOOK_TITLE_RE.search(title))
            and not BOUNDARY_BOOK_EXCLUDE_RE.search(title))


def is_trial_picture_book(asin) -> bool:
    """紙の絵本の試し (navi-brain#278) の本か。root は「本」なので、一覧の本だけを通す。"""
    try:
        try:
            import picture_book_trial
        except ImportError:  # pragma: no cover - repo root から import された場合
            from scripts import picture_book_trial  # type: ignore[no-redef]
        return picture_book_trial.is_trial(asin)
    except Exception:  # noqa: BLE001 — 読めなければ通さない (従来どおり)
        return False


def is_non_target_title(title) -> bool:
    """商品名が知育玩具でない種類 (NON_TARGET_TITLE_RE) を指すか。"""
    return isinstance(title, str) and bool(NON_TARGET_TITLE_RE.search(title))


def classify_genre(browse_nodes, asin=None, title=None):
    """browse_nodes からジャンル判定を返す。

    Returns:
        (verdict, category_nodes)
        verdict: "pass" | "flag" | "indeterminate"
        category_nodes: 判定に使った実カテゴリノードのリスト (indeterminate なら [])

    - asin が ALLOWED_ASINS か紙の絵本の試し (navi-brain#278) にあれば無条件 "pass"
    - root が null のノードは判定不能として無視する (2026-07-08 の
      browseNodes.ancestor resource 追加より前の snapshot は全ノード root=null)
    - STORE_NODE_IDS は実カテゴリではないので除外
    - 残った実カテゴリノードが 0 件 → "indeterminate" (fail-open で通す)
    - ALLOWED_ROOTS の root か ALLOWED_NODE_IDS のノードが 1 つでもあれば → "pass"
    - どちらも無ければ → "flag"。ただし title が境界の知育絵本 (is_boundary_book_title)
      なら "pass" (#3311 段階 2。title を渡さない呼び出しは従来どおり)
    """
    rooted = [nd for nd in (browse_nodes or []) if isinstance(nd, dict) and nd.get("root")]
    cat = [nd for nd in rooted if nd.get("id") not in STORE_NODE_IDS]
    if asin and (asin in ALLOWED_ASINS or is_trial_picture_book(asin)):
        return "pass", cat
    if not cat:
        return "indeterminate", []
    if {nd["root"] for nd in cat} & ALLOWED_ROOTS:
        return "pass", cat
    if {nd.get("id") for nd in cat} & set(ALLOWED_NODE_IDS):
        return "pass", cat
    if is_boundary_book_title(title):
        return "pass", cat
    return "flag", cat


def is_flagged_snapshot(per_asin_root, asin) -> bool:
    """``<per_asin_root>/<ASIN>/amazon.json`` の browse_nodes がジャンル不一致 ("flag") か。
    商品名が知育玩具でない種類 (is_non_target_title) のときも True。

    first-party (omcha-ops#264) は検索を通らないので取得時ゲートが効かない。
    pick 時にこれで外す (#9155)。snapshot が無い・壊れている・判定不能なら False
    (fail-open: 判定の失敗で pick を止めない)。
    """
    try:
        try:
            import product_image
        except ImportError:  # pragma: no cover - repo root から import された場合
            from scripts import product_image  # type: ignore[no-redef]
        item = product_image.load_amazon_item(per_asin_root, asin)
        if not item:
            return False
        if asin not in ALLOWED_ASINS and is_non_target_title(item.get("title")):
            return True
        verdict, _ = classify_genre(item.get("browse_nodes"), asin=asin, title=item.get("title"))
    except Exception:
        return False
    return verdict == "flag"
