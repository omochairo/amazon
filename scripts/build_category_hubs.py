"""Build information-type category hub feature lists (Issue #2687 / 柱1).

実SERP×DA 検証 (#2690) で「テーマ別ランキング hub」が DA11 射程内 (英語/
プログラミング/算数) と確定。bare head ("おもちゃ ランキング") や取引型/
navigational は対象外。本 script は商品 (data/articles/*.json) をテーマに分類し、
知育スコア順に束ねた hub 用 feature データを出力する。746 商品を spoke として
情報型 hub に内部リンクで集約する柱1の中核。

Reads:
    data/articles/*.json   (article body; excludes *.quality.json etc.)

Writes:
    hugo/data/features/<theme>.json   (feature layout が feature_type で読む)

build_feature_lists.py の loader / scorer / serializer を再利用する (スコアは
score_calculator で再計算 = 記事ページ表示値と一致)。外部 API 呼び出しなし。
"""
from __future__ import annotations

import argparse
import json
import logging
import re
import unicodedata
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from brand_normalizer import normalize as normalize_brand  # noqa: E402
from ranking_dates import resolve_entry_dates, today_jst  # noqa: E402
import price_overlay  # noqa: E402
from score_claims import LOW_TOTAL_MAX  # noqa: E402
from build_feature_lists import (  # noqa: E402
    PRICE_BANDS,
    _dedupe_by_asin,
    _is_article_json,
    _now_iso,
    _record_to_payload_common,
    age_min_months_from_article,
    load_articles,
    overlay_amazon_images,
    overlay_current_prices,
    parse_min_months,  # noqa: F401 - 互換のため bch.parse_min_months を残す
)

logger = logging.getLogger("build_category_hubs")


# モンテッソーリ hub 用の signal 群 (#3654)。「モンテッソーリ」tag を持たない木製
# 教具 (積み木/型はめ/紐通し等) が多数取りこぼされる実態 (実測: 語彙一致 40 件中
# ivs>=3.8 は 2 件だが、木製 AND モンテ的教具形態の高スコア商品が別に 6 件埋もれる)
# に対応するため、明示語 (include) に加えて「天然素材 AND 教具形態」の両群一致を
# 第 2 の合格経路 (all_of) として持つ。過剰マッチ (量産プラ/キャラ/電子玩具) は
# _MONTESSORI_DENY で fail-closed。
_MONTESSORI_WOOD = [
    "木製", "木のおもちゃ", "無垢", "ブナ材", "ぶな材", "beech", "天然木",
]
_MONTESSORI_FORM = [
    "型はめ", "型落とし", "紐通し", "ひもとおし", "ペグ", "スタッキング",
    "日常生活", "はさみの練習", "ボタンかけ", "分類", "並べ替え",
    "感覚教育", "実物大", "自己教育", "円柱", "はめ込みパズル",
]
_MONTESSORI_DENY = [
    "lego", "レゴ", "デュプロ", "duplo", "アンパンマン", "フィッシャープライス",
    "fisher", "ディズニー", "disney", "トミカ", "プラレール", "電子", "光る",
]

# 図形・空間認識 hub 用 DENY (#2687 柱1 / #2690 iroya 型テーマ拡張)。図形/立体/
# 空間の語はキャラ立体パズルや量産構成玩具にも現れるため、ライセンスキャラ・乗り物
# を除外して編集型ランキングの品質を保つ。レゴは character セットが大量に混入する
# ため除外 (レゴクラシックの構成玩具は将来 supply 判断で個別追加余地あり)。
_SHAPE_DENY = [
    "トミカ", "プラレール", "シンカリオン", "アンパンマン", "ディズニー", "disney",
    "リカちゃん", "シルバニア", "レゴ", "lego", "デュプロ", "duplo", "ニンジャゴー",
    "ソニック", "マリオ", "ポケモン", "すみっこ", "すみっコ", "妖怪",
]

# 楽器・リズム hub 用 DENY。図形 hub と違いキャラ楽器 (アンパンマン ピアノ等) は
# この棚の需要の中心なので除外しない。「ドラム」がナーフのドラムマガジンに、
# 「ピアノ」がレゴの大人向けセットに当たるため、それらと英語 hub の商品を除く。
_MUSIC_DENY = [
    "ナーフ", "nerf", "ブラスター", "ドラムマガジン",
    "レゴ", "lego", "英語", "えいご",
]


# テーマ定義。exclude のいずれにもマッチせず、かつ include のいずれかにマッチする
# (または all_of の全群にマッチする) 商品が候補。マッチは title+name+tags+keywords
# +features+edu_domains を結合した小文字テキストへの部分文字列照合。keyword は
# #2690 の spoke 実測を踏まえ精度優先。min_ivs は省略時 CLI 既定 (3.8) を使う。
THEMES: dict[str, dict[str, Any]] = {
    "english": {
        "label": "英語",
        "include": [
            "英語", "えいご", "アルファベット", "フォニックス",
            "english", "abcの", "abc絵", "abcカード", "バイリンガル",
        ],
        "exclude": ["建設"],
        # 上位一覧の同一メーカー上限 (navi-brain#240: 24 件中 13 件が 1 社だった)。
        # 年齢・遊び方の節には掛けない。
        "max_per_brand": 6,
        # 説明書・盤面の言語の但し書きは「英語のおもちゃ」の根拠にしない。この部分だけを
        # 消してから include を照合する (他に英語の要素がある商品はそのまま残る)。
        "ignore": [
            r"英語表記(?:です|を含|が含)",
            r"外国語表記[（(][^）)。]{0,30}[）)]",
            r"(?:説明書|ガイドブック)[^。（）()]{0,8}[（(][^）)。]{0,20}英語[^）)。]{0,20}[）)]",
            r"説明書[：:はも]\s*英語(?!学習|教育|教材)",
            # 「ひらがな、カタカナ、すうじ、ABCの練習」のように、ABC・アルファベットが
            # 日本語の文字の練習と並ぶ項目の 1 つにすぎない商品は英語のおもちゃとしない
            # (navi-brain#240: スイスイおえかき れんしゅうボード)。並びの部分だけを消すので、
            # 題名などに別の英語の要素がある商品は残る。並びの途中に英語の語があるとき
            # (「ひらがなと英語のabc」) は消さない。
            r"(?:ひらがな|カタカナ)"
            r"(?:(?!英語|えいご|english|バイリンガル|フォニックス)[^。<]){0,30}?"
            r"(?:abc|アルファベット)",
        ],
    },
    "programming": {
        "label": "プログラミング",
        "include": [
            "プログラミング", "programming", "コーディング",
            "論理的思考", "プログラム的思考", "scratch", "スクラッチ",
        ],
        "exclude": [],
    },
    "math": {
        "label": "算数",
        "include": [
            "算数", "計算", "九九", "そろばん", "たし算", "ひき算",
            "足し算", "引き算", "数の概念", "数量感覚", "アバカス",
        ],
        "exclude": [],
    },
    "montessori": {
        "label": "モンテッソーリ",
        # 明示語 (単独で合格) — merchant が「モンテッソーリ」を自称する商品を拾う。
        "include": ["モンテッソーリ", "montessori", "モンテ", "教具"],
        # 第 2 経路: 天然素材群 AND 教具形態群 の両方にマッチ (取りこぼし回収)。
        "all_of": [_MONTESSORI_WOOD, _MONTESSORI_FORM],
        "exclude": _MONTESSORI_DENY,
        # テーマ既定 (3.8) だと適格 2 件で thin hub になるため 3.4 に個別緩和し 10 件
        # 確保 (#3654 owner 承認)。閾値感度で 3.3 だと 21 件へ低スコアクラスタが流入
        # するため 3.4 が「勝てるゾーンの品質」を保てる上限。
        "min_ivs": 3.4,
    },
    "shape": {
        # 図形・空間認識 (#2690 iroya 型テーマ拡張・供給レディで実装)。マグ・フォーマー
        # 等の磁石構成・立体パズル・タングラム・図形モザイクを束ねる情報型 hub。実測で
        # ivs>=3.8 の適格が 17 件・14 ブランド揃うため min_ivs 緩和は不要。既存 math hub
        # (計算/数のみ) とは include が重ならず near-duplicate 化しない (重複は 4/17 と低い)。
        "label": "図形・空間",
        "include": [
            "図形", "立体パズル", "立体図形", "タングラム", "パターンブロック",
            "空間認識", "幾何", "ジオボード", "マグ・フォーマー", "マグフォーマー",
            "図形モザイク", "ペントミノ",
        ],
        "exclude": _SHAPE_DENY,
    },
    "music": {
        # 楽器・リズム (brain#67)。タグ「リズムゲーム」が「リズム おもちゃ ○○」で
        # 2 ページ目に出ていたが、受け皿になる hub が無かった。ivs>=3.8 の適格が
        # 約 70 件あり、既存 hub との重複は top-24 中 2 件。
        "label": "楽器・リズム",
        "include": [
            "楽器", "ピアノ", "木琴", "鉄琴", "シロフォン", "シロホン", "モッキン",
            "ドラム", "太鼓", "たいこ", "リズム", "音ゲー", "マラカス", "カスタネット",
            "タンバリン", "鍵盤", "音感", "リトミック",
        ],
        "exclude": _MUSIC_DENY,
    },
    "hiragana": {
        # ひらがな・文字 (navi-brain#211 L2 の 1 本目。scripts/genre_hub_candidates.py で
        # 記事 50 本・3.8 以上 31 本・既存のページとの重なり 2 割で通った)。
        # 「文字」「もじ」は「頭文字D」や電子玩具の説明文 (文字が光る等) に広く当たるので入れない。
        # 「カタカナ」だけの商品はほぼ全部ひらがなにも当たるので足さない。
        "label": "ひらがな・文字",
        # テキストは NFKC していないので全角の「５０音」も並べる
        "include": ["ひらがな", "平仮名", "あいうえお", "五十音", "50音", "５０音"],
        # 付属品の説明にだけ出る (日本地図パズルの「ひらがなシール」)・遊べる条件の説明
        # (「ひらがなが読めなくても楽しめる」カードゲーム)。紙のワーク・ドリルはおもちゃの棚ではなく、
        # 導入文の「ドリルは嫌がる」読者に勧める物でもないので外す (2026-12-03 の実データで 2 件)
        "exclude": ["日本地図", "ひらがなが読めなく", "ワーク", "ドリル"],
    },
    "ride-on": {
        # 乗用玩具・キックバイク・手押し車 (2026-12-03)。「乗用玩具 ランキング」「乗り物 おもちゃ ランキング」が
        # タグのページに着いていて、受け皿の特集が無かった。記事 35 本・3.8 以上 15 本・既存のページとの重なりは
        # アンパンマンの特集と 4 割。「乗り物」はミニカー・電車のおもちゃ全般に当たるので入れない。
        # レゴ・シルバニアの乗り物セット・ミニカーは外す。説明文で手押し車に触れるだけの知育ボックスと、
        # バランスバイクの専用スタンド (付属品) も外す (2026-12-03 の実データ)
        "label": "乗用玩具・キックバイク",
        "include": ["乗用玩具", "乗用", "キックバイク", "三輪車", "ストライダー", "足けり", "手押し車",
                    "バランスバイク"],
        "exclude": ["レゴ", "lego", "シルバニア", "ミニカー", "専用スタンド", "指先レッスン",
                    # 頭を押すと動く卓上のプッシュトイ (タグに「手押し車」が付いている)
                    "プッシュ＆ゴー", "プッシュ&ゴー"],
    },
    "kotoba": {
        # ことば・語彙 (2026-12-03)。navi への検索で「ことば おもちゃ ランキング」「パソコン おもちゃ
        # ランキング」がタグのページに着いていて、受け皿の特集が無かった。計算・ひらがなと同じ「育つ力」の特集。
        # 「おしゃべり」単独は話すだけの電子玩具 (キャッチャー・ハンマー) に広く当たり、「かるた」は
        # 「かかるため」に、「会話」は人狼などの会話ゲームに当たるので入れない。「英語」は外さない
        # (ことばずかん・おとずかんは英語モード付き)。英語が主のバイリンガル・フォニックス・英単語は外す
        "label": "ことば・語彙",
        # 「言葉」「語彙」単独は説明文の「言葉の発達」「語彙力を伸ばせる」に当たり、おままごと・ブロック・
        # パズルが混ざる (2026-12-03 の実データで 5 件) ので、商品の種類を表す語で拾う。「パソコン」単独は
        # AC アダプター・ロボットの説明に当たるので、パソコン型の商品名の語を並べる
        "include": ["ことば", "言葉遊び", "言葉あそび", "発語", "しりとり", "絵カード",
                    "おとずかん", "おしゃべりずかん", "パウフェクトずかん",
                    "知育パソコン", "おしゃべりパソコン", "ラーニングパソコン", "図鑑パソコン", "タッチパソコン",
                    "アンパンマンパソコン", "知育パッド", "知育タブレット", "キッズタブレット"],
        # 付属品 (epico・アダプタ)、説明文の言い回し (言葉を使わず・イタリアの言葉・プレイヤーの言葉 等)、
        # 地図パズルの「世界のことば」、紙のワーク・ドリル (2026-12-03 の実データで確かめた)
        "exclude": ["バイリンガル", "アルファベット", "フォニックス", "英単語", "おえかき", "お絵かき",
                    "epico", "イーピコ", "アダプタ", "世界地図", "日本地図", "言葉を使わず", "言葉の代わり",
                    "イタリアの言葉", "プレイヤーの言葉", "言葉を選んでしゃべら", "ワーク", "ドリル",
                    "すくすくノート"],
    },
    "craft-science": {
        # 工作・実験キット (navi-brain#218 のまとめの予定表 craft-science-kits。目標の記事 40 本を
        # 超えた 2026-12-03 に作った。夏の自由研究のほか、通年の贈り物の需要もある)。
        # 「工作」「実験」「科学」単独は知育の領域・説明文に広く出るので、キットの形の語に絞る。
        # 「組み立てキット」はプラモデル (ミニプラ・AMK) に当たるので入れない (「組立キット」は入れる)
        "label": "工作・実験キット",
        "include": [
            "工作キット", "工作セット", "実験キット", "実験セット", "自由研究", "科学キット",
            "サイエンスキット", "サイエンスセット", "顕微鏡", "電子工作", "鉱物", "化石発掘",
            "発掘キット", "望遠鏡", "学研の科学", "クラフトキット", "制作キット", "組立キット",
            "ダンボール工作", "科学工作", "実験・科学",
        ],
        # まとめの予定表の exclude と同じ考え方: 乗り物・人形・ブロックの商品の説明文に出る語
        # (トミカの「化石運搬車」・レゴの「組立キット」)、プラモデル、体験の題材に「化石発掘」を
        # 挙げるだけの電子玩具 (ePICO)
        "exclude": ["トミカ", "プラレール", "カードゲーム", "ドール", "シルバニア", "レゴ", "lego",
                    "ナーフ", "ミニプラ", "プラモデル", "ガンダム", "トランスフォーマー", "epico", "イーピコ",
                    # 材料だけの商品 (まとめの予定表の exclude と同じ)
                    "竹ひご", "檜棒"],
    },
}


# 年齢 hub 定義 (#2687 柱1・年齢軸)。テーマ hub と異なり数値軸 = 対象年齢から
# 抽出した「最小推奨年齢 (月)」でバケットへ単一所属させる。年齢の読み方はカードの
# 年齢表示と同じ age_min_months_from_article (product.target_age 優先。#165 T8)。範囲オーバーラップ
# (3歳以上 を 3/4/5歳 hub に重複所属) させると隣接 age hub が near-duplicate 化し
# #2765 で潰した hub カニバリを再発させるため、最小年齢アンカーで 1 商品 1 hub に限定。
# min_months <= x < max_months。max=216 (18歳) で adult 玩具を全 hub から除外。
AGE_HUBS: dict[str, dict[str, Any]] = {
    "age-0": {"label": "0歳", "min_months": 0, "max_months": 12},
    "age-1": {"label": "1歳", "min_months": 12, "max_months": 24},
    "age-2": {"label": "2歳", "min_months": 24, "max_months": 36},
    "age-3": {"label": "3歳", "min_months": 36, "max_months": 48},
    "age-4": {"label": "4〜5歳", "min_months": 48, "max_months": 72,
              # 比較表だけ 4 歳と 5 歳 (年長) の 2 節に分ける (#165 T8)。
              # 年齢の読み方は hub と同じ最小推奨年齢 (月)。
              "compare_sections": [
                  {"key": "age-4y", "label": "4歳向け", "min_months": 48, "max_months": 60},
                  {"key": "age-5y", "label": "5歳（年長）向け", "min_months": 60, "max_months": 72},
              ]},
    "age-6": {"label": "6歳以上", "min_months": 72, "max_months": 216},
}

# 年齢 hub の上位 (top-n) に載せる同一メーカーの上限。24 件なら 6 メーカー以上が並ぶ。
AGE_MAX_PER_BRAND = 4

# navi-brain#166 F15: ランキング初登場を発売・予約商品の代理指標として扱う。
NEW_ARRIVAL_WINDOW_DAYS = 30
NEW_ARRIVAL_RECENT_DAYS = 7
NEW_ARRIVAL_MAX = 6
NEW_ARRIVAL_MIN = 4
NEW_ARRIVAL_MAX_PER_BRAND = 2
NEW_ARRIVAL_AGE_LOOKBACK_MONTHS = 12

# 直近30日で3日以上ランク入りした商品を、販売実績が見える候補として前に出す。
RANK_DAYS_PRIORITY_THRESHOLD = 3

# navi-brain#166 F10: クリスマス × 年齢の特集ページ (K が案 A を選んだ)。
# 一覧は検索語のデータに出た組み合わせだけ (集計は navi-brain#166)。ここに無いページは作らない。
# 誕生日 × 年齢は BDAY_PAGES (2026-12-03 に K が「作らない」を覆した。年齢 hub の題から「誕生日」を外して食い合いを避ける)。
# lo / hi は診断 (hugo/assets/js/diagnosis_core.js の AGES) と同じ月齢の幅で、選び方も
# 診断の「プレゼント・〜10,000円・バランスよく」の採点 (scoreItem) に合わせている。
# hub は歯止めで比べる年齢 hub。4歳・5歳はどちらも age-4 (4〜5歳) と比べる。
#
# navi-brain#214 第 2 弾: 3〜5 歳の男の子・女の子 (gender) と小学生の学年 (grade) のページを足し、
# 小学生 (xmas-age-6) は学年の早見表と各学年の代表 (school) に作り替える。並びは作る順:
# 男女のページを先に作り、同じ年齢の男女共通のページはそれと重ならないように後から選ぶ。
#   kind   : age (年齢・男女共通) / gender / grade / school
#   age    : リンク・まとめで使う年齢のキー ("3" "low" など)
#   gender : boy / girl (gender のページだけ)
#   win    : (gradeのページ) 対象年齢の下限がこの幅に入る物だけ。core は年齢の合い方の満点の幅
XMAS_PAGES: dict[str, dict[str, Any]] = {
    "xmas-age-0": {"label": "0歳", "lo": 0, "hi": 11, "hub": "age-0", "kind": "age", "age": "0"},
    "xmas-age-1": {"label": "1歳", "lo": 12, "hi": 23, "hub": "age-1", "kind": "age", "age": "1"},
    "xmas-age-2": {"label": "2歳", "lo": 24, "hi": 35, "hub": "age-2", "kind": "age", "age": "2"},
    "xmas-age-3-boy": {"label": "3歳の男の子", "lo": 36, "hi": 47, "hub": "age-3", "kind": "gender",
                       "age": "3", "gender": "boy", "age_label": "3歳"},
    "xmas-age-3-girl": {"label": "3歳の女の子", "lo": 36, "hi": 47, "hub": "age-3", "kind": "gender",
                        "age": "3", "gender": "girl", "age_label": "3歳"},
    "xmas-age-3": {"label": "3歳", "lo": 36, "hi": 47, "hub": "age-3", "kind": "age", "age": "3"},
    "xmas-age-4-boy": {"label": "4歳の男の子", "lo": 48, "hi": 59, "hub": "age-4", "kind": "gender",
                       "age": "4", "gender": "boy", "age_label": "4歳"},
    "xmas-age-4-girl": {"label": "4歳の女の子", "lo": 48, "hi": 59, "hub": "age-4", "kind": "gender",
                        "age": "4", "gender": "girl", "age_label": "4歳"},
    "xmas-age-4": {"label": "4歳", "lo": 48, "hi": 59, "hub": "age-4", "kind": "age", "age": "4"},
    "xmas-age-5-boy": {"label": "5歳の男の子", "lo": 60, "hi": 71, "hub": "age-4", "kind": "gender",
                       "age": "5", "gender": "boy", "age_label": "5歳"},
    "xmas-age-5-girl": {"label": "5歳の女の子", "lo": 60, "hi": 71, "hub": "age-4", "kind": "gender",
                        "age": "5", "gender": "girl", "age_label": "5歳"},
    "xmas-age-5": {"label": "5歳", "lo": 60, "hi": 71, "hub": "age-4", "kind": "age", "age": "5"},
    # 学年: 対象年齢の下限で窓を作る (#214 5 章。低学年 5〜7 歳・中学年 7〜9 歳・高学年 8 歳〜)。
    # 高学年は下限 10 歳〜を満点にして、8〜9 歳〜は減点する (幼すぎる物を上に出さない)
    "xmas-grade-low": {"label": "小学校低学年", "lo": 72, "hi": 95, "hub": "age-6", "kind": "grade",
                       "age": "low", "win": (60, 95), "core": (72, 95), "budget": 15000},
    "xmas-grade-mid": {"label": "小学校中学年", "lo": 96, "hi": 119, "hub": "age-6", "kind": "grade",
                       "age": "mid", "win": (84, 119), "core": (96, 119), "budget": 15000},
    "xmas-grade-high": {"label": "小学校高学年", "lo": 120, "hi": 155, "hub": "age-6", "kind": "grade",
                        "age": "high", "win": (96, 155), "core": (120, 155), "budget": 15000},
    "xmas-age-6": {"label": "小学生", "lo": 72, "hi": 155, "hub": "age-6", "kind": "school", "age": "school",
                   "budget": 15000},
}
XMAS_TOP_N = 15             # navi-brain#214 v2: 競合の 1 ページの提案数に近づける (12 → 15)
XMAS_MIN_ITEMS = 12          # これに届かないページは作らない (薄いページを出さない。#214 で 8 → 12)
XMAS_BUDGET_MAX = 10000      # 診断の「〜10,000円 クリスマス・特別な日に」
XMAS_MAX_PER_BRAND = 2       # 診断の diversify と同じ
XMAS_OVERLAP_MAX = 0.6       # 年齢 hub の上位・ほかのクリスマスページとこの割合以上同じなら作らない
XMAS_HUB_COMPARE_N = 24      # 比べる年齢 hub の上位件数
XMAS_MAX_FROM_HUB = 6        # 年齢 hub の上位から選ぶのはここまで (12 件の半分。select_xmas_items)
# navi-brain#214 第 2 弾: 同じ年齢の男の子・女の子・男女共通のページどうしは 5 割未満 (15 件中 7 件まで)
XMAS_PAIR_OVERLAP_MAX = 0.5
XMAS_PAIR_SHARED_MAX = 7
XMAS_GENDER_MIN_VOICED = 6   # 男の子・女の子のページは、その性別に贈った声のある商品が 15 件中これ以上 (4 割。2026-12-02 の実データで最少は 5 歳の女の子の 7 件)
XMAS_ADJ_SHARED_MAX = 8      # 別の年齢の同じ性別のページとは 15 件中 8 件まで (歯止めの 6 割未満)
XMAS_VOICE_BONUS = 12.0      # その性別に贈った声がある (主な加点。年齢の合い方 1 段より少し大きい)
XMAS_TYPE_BONUS_MAX = 4.0    # その年齢・性別で声が多い遊びのタイプ (声の加点の 3 分の 1。同点を分ける程度)
XMAS_TYPE_MIN_VOICED = 15    # 声のある商品がこれ未満の組はタイプの加点を使わない (少ない件数の比率は当てにならない)
XMAS_SCHOOL_PER_GRADE = 4    # 小学生のまとめに出す各学年の代表
XMAS_TYPE_WEIGHTS_PATH = Path("data/xmas_type_weights.json")
XMAS_GRADE_PENALTY = 8.0     # 高学年で対象年齢の下限が core より下 (8〜9 歳〜) の物の年齢の点

# 誕生日 × 年齢の特集ページ (2026-12-03 K の決定。navi-brain#166 F10 の「作らない」を覆した)。
# 年齢 hub は誕生日の検索語でほとんど選ばれていなかったので、誕生日の語は年齢 hub の題から外し、
# こちらのページで受ける。選び方はクリスマスページと同じ (xmas_score・select_xmas_items。贈り物・
# 〜1万円・年齢の合い方)。0 歳は出産祝いで誕生日の語が無いので作らない。男女別の検索語は出ていない。
# 同じ年齢のクリスマスページとは BDAY_XMAS_SHARED_MAX 件までにして、同じ商品が並ぶだけのページにしない。
#   xmas : 比べる同じ年齢のクリスマスページ (できていなければ比べない)
BDAY_PAGES: dict[str, dict[str, Any]] = {
    "birthday-age-1": {"label": "1歳", "lo": 12, "hi": 23, "hub": "age-1", "kind": "age", "age": "1",
                       "xmas": "xmas-age-1"},
    "birthday-age-2": {"label": "2歳", "lo": 24, "hi": 35, "hub": "age-2", "kind": "age", "age": "2",
                       "xmas": "xmas-age-2"},
    "birthday-age-3": {"label": "3歳", "lo": 36, "hi": 47, "hub": "age-3", "kind": "age", "age": "3",
                       "xmas": "xmas-age-3"},
    "birthday-age-4": {"label": "4歳", "lo": 48, "hi": 59, "hub": "age-4", "kind": "age", "age": "4",
                       "xmas": "xmas-age-4"},
    "birthday-age-5": {"label": "5歳", "lo": 60, "hi": 71, "hub": "age-4", "kind": "age", "age": "5",
                       "xmas": "xmas-age-5"},
    # 小学生: 誕生日の検索語は学年でなく「小学生」「6歳」。予算はクリスマスの学年ページと同じ 1万5千円
    "birthday-age-6": {"label": "小学生", "lo": 72, "hi": 155, "hub": "age-6", "kind": "age", "age": "school",
                       "xmas": "xmas-age-6", "budget": 15000},
}
BDAY_XMAS_SHARED_MAX = 7      # 同じ年齢のクリスマスページとは 15 件中 7 件まで (5 割未満)
BDAY_OCCASION = "誕生日"


def _merge_price_bands(keys: list[str]) -> tuple[int, int]:
    members = [b for b in PRICE_BANDS if b["key"] in keys]
    if len(members) != len(keys):
        raise ValueError(f"unknown PRICE_BANDS key in {keys}")
    return min(b["price_min"] for b in members), max(b["price_max"] for b in members)


# 年齢 hub 冒頭の予算別比較表 (#165 T8)。帯の区切りは /cospa/ の価格帯
# (build_feature_lists.PRICE_BANDS) をまとめたもので、境目を /cospa/ と揃える。
COMPARE_BANDS: list[dict[str, Any]] = []
for _key, _label, _members in (
    ("lt3000", "〜¥3,000", ["lt1000", "1000-2000", "2000-3000"]),
    ("3000-5000", "¥3,000-¥5,000", ["3000-5000"]),
    ("5000-10000", "¥5,000-¥10,000", ["5000-7000", "7000-10000"]),
    ("10000plus", "¥10,000以上", ["10000-20000", "20000plus"]),
):
    _lo, _hi = _merge_price_bands(_members)
    COMPARE_BANDS.append({"key": _key, "label": _label, "price_min": _lo, "price_max": _hi})

# 帯ごとの件数。4 帯 x 3 件 = 最大 12 件。
COMPARE_PER_BAND = 3
# 表 (節) 全体がこれ未満なら出さない。比べる相手が少ない表は役に立たない。
COMPARE_MIN_ITEMS = 5


def load_rank_history(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8")).get("history", {})
    except (OSError, json.JSONDecodeError):
        return {}


def rank_metrics(history: dict[str, Any], asin: str, today: date | None = None) -> tuple[int, int]:
    """historyのMM-DDを直近30日の日付に展開し、distinct日数と最高順位を返す。

    MM-DD は JST。today を省くと JST の今日 (GitLab の UTC ビルドでも 0〜9 時 JST の当日分を落とさない)。
    年の解釈は ranking_dates.resolve_entry_dates (挿入順で遡る) に任せる。
    """
    today = today or today_jst()
    start = today - timedelta(days=29)
    days: dict[date, int] = {}
    rows = (history.get(asin) or {}).get("history", [])
    if not isinstance(rows, list):
        return 0, 0
    for row, appeared in zip(rows, resolve_entry_dates(rows, today)):
        if appeared is None:
            continue
        try:
            rank = int(row["r"])
        except (KeyError, TypeError, ValueError):
            continue
        if start <= appeared <= today:
            days[appeared] = min(rank, days.get(appeared, rank))
    return len(days), min(days.values(), default=0)


def first_last_seen(history: dict[str, Any], asin: str, today: date | None = None) -> tuple[date | None, date | None]:
    """navi-brain#166 F15: 挿入順のランキング履歴から初回・最終観測日を得る。"""
    today = today or today_jst()
    rows = (history.get(asin) or {}).get("history", [])
    if not isinstance(rows, list):
        return None, None
    dates = [d for d in resolve_entry_dates(rows, today) if d is not None and d <= today]
    return (min(dates), max(dates)) if dates else (None, None)


_RELEASE_DATE_RE = re.compile(
    r"(?<!\d)(?P<y>\d{4})(?:年|[/.\-])(?P<m>\d{1,2})(?:月|[/.\-])(?P<d>\d{1,2})(?!\d)日?")
# 日付の直後にこれが「発売」より先に来たら、発売日ではなく出荷日・予約開始日などとみなす
_NOT_RELEASE_WORDS = ("出荷", "発送", "入荷", "お届け", "到着", "開始", "受付", "締切", "まで")


def parse_release_date(name: str) -> date | None:
    """navi-brain#166 F15: 楽天タイトルの発売日表記だけを安全に抽出する。

    採るのは「2026年11月21日発売」(日付の直後 8 字以内に「発売」) と
    「【予約 2026/11/21】」(日付の直前 8 字以内に「予約」) の形だけ。
    直後に「出荷・発送・開始」などが「発売」より先に来るもの、直前が「予約開始・予約受付」
    のものは採らない (出荷日・予約の受付開始日を発売日と取り違えないため)。
    型番などの長い数字の一部には当てない (前後が数字なら不一致)。
    """
    if not isinstance(name, str):
        return None
    for match in _RELEASE_DATE_RE.finditer(name):
        tail = name[match.end():match.end() + 8]
        head = name[max(0, match.start() - 8):match.start()]
        release_at = tail.find("発売")
        not_release_at = min((i for i in (tail.find(w) for w in _NOT_RELEASE_WORDS) if i >= 0), default=-1)
        if not_release_at >= 0 and (release_at < 0 or not_release_at < release_at):
            continue
        reserved = "予約" in head and "予約開始" not in head and "予約受付" not in head
        if release_at < 0 and not reserved:
            continue
        try:
            return date(int(match.group("y")), int(match.group("m")), int(match.group("d")))
        except ValueError:
            continue
    return None


def select_new_arrivals(records, history, min_months_index, brand_index, *, today=None,
                        age_range=None, low_total_max=LOW_TOTAL_MAX):
    """navi-brain#166 F15: 初登場・直近掲載・年齢・スコアで新着商品を選ぶ。"""
    today = today or today_jst()
    start = today - timedelta(days=NEW_ARRIVAL_WINDOW_DAYS - 1)
    recent_start = today - timedelta(days=NEW_ARRIVAL_RECENT_DAYS - 1)
    candidates = []
    for rec in records:
        first, last = first_last_seen(history, rec.asin, today)
        mm = min_months_index.get(rec.asin)
        if first is None or last is None or not (start <= first <= today) or not (recent_start <= last <= today):
            continue
        if mm is None or rec.ivs_100 is None or rec.ivs_100 <= low_total_max:
            continue
        if age_range is not None and not (age_range[0] <= mm < age_range[1]):
            continue
        days, best = rank_metrics(history, rec.asin, today)
        rec.first_seen, rec.rank_days_30, rec.best_rank_30 = first, days, best
        release = parse_release_date((history.get(rec.asin) or {}).get("name", ""))
        rec.release_date = release if release and (release >= today or 0 < (today - release).days <= 30) else None
        rec.release_upcoming = bool(rec.release_date and rec.release_date >= today)
        candidates.append(rec)
    candidates.sort(key=lambda r: (-r.first_seen.toordinal(), rank_metrics(history, r.asin, today)[1] or 10**9,
                                   -(r.ivs_100 or 0), r.asin))
    picked, held, used = [], [], {}
    for rec in candidates:
        brand = brand_index.get(rec.asin)
        if brand is not None and used.get(brand, 0) >= NEW_ARRIVAL_MAX_PER_BRAND:
            held.append(rec)
            continue
        if brand is not None:
            used[brand] = used.get(brand, 0) + 1
        picked.append(rec)
        if len(picked) >= NEW_ARRIVAL_MAX:
            break
    # 上限で外した品だけで NEW_ARRIVAL_MIN に届かないとき (例: 3 歳はバンダイが多い) は、
    # 枠ごと消すより偏りを残す (_cap_per_brand と同じ考え方)。戻すのは MIN までで、
    # 並びは元の順 (初登場の新しい順) に揃える。
    if len(picked) < NEW_ARRIVAL_MIN and held:
        order = {id(rec): pos for pos, rec in enumerate(candidates)}
        picked.extend(held[:NEW_ARRIVAL_MIN - len(picked)])
        picked.sort(key=lambda r: order[id(r)])
    return picked


def _new_arrivals_payload(items):
    payload = []
    for idx, rec in enumerate(items, start=1):
        item = _record_to_payload_common(rec, idx)
        if hasattr(rec, "brand"):
            item["brand"] = rec.brand
        item.update({"first_seen": rec.first_seen.isoformat(), "first_seen_label": f"{rec.first_seen.month}/{rec.first_seen.day}",
                     "rank_days_30": rec.rank_days_30, "best_rank_30": rec.best_rank_30})
        if rec.release_date:
            item.update({"release_date": rec.release_date.isoformat(),
                         "release_label": f"{rec.release_date.month}/{rec.release_date.day}",
                         "release_upcoming": rec.release_upcoming})
        payload.append(item)
    return payload


def prioritize_ranked(items, history: dict[str, Any], today: date | None = None):
    """既存の選抜済み商品内で閾値商品だけを優先し、実績値を付与する。"""
    decorated = []
    for pos, rec in enumerate(items):
        days, best = rank_metrics(history, rec.asin, today)
        if days:
            rec.rank_days_30, rec.best_rank_30 = days, best
        decorated.append((pos, rec, days))
    decorated.sort(key=lambda x: (0 if x[2] >= RANK_DAYS_PRIORITY_THRESHOLD else 1,
                                  -x[2] if x[2] >= RANK_DAYS_PRIORITY_THRESHOLD else x[0],
                                  -(x[1].ivs_100 or 0) if x[2] >= RANK_DAYS_PRIORITY_THRESHOLD else 0,
                                  x[0]))
    return [x[1] for x in decorated]


def build_min_months_index(articles_dir: Path) -> dict[str, int]:
    """{asin: 最小推奨年齢(月)} を返す。同一 ASIN 複数ファイルは最小値を採用。"""
    index: dict[str, int] = {}
    if not articles_dir.exists():
        logger.warning("articles_dir does not exist: %s", articles_dir)
        return index
    for path in sorted(articles_dir.glob("*.json")):
        if not _is_article_json(path):
            continue
        try:
            with path.open(encoding="utf-8") as f:
                raw = json.load(f)
        except (OSError, json.JSONDecodeError):
            continue
        asin = (raw.get("product") or {}).get("asin")
        if not asin:
            continue
        # カードの年齢表示と同じ読み方 (#165 T8)。確認済みの年齢 (data/age_overrides.json)
        # が最優先、節句・正月の飾り物は None (#9186)、その後は product.target_age →
        # product.age_range → persona_fit.age_range → technical_specs.age_range。
        # 以前は persona_fit.age_range だけを読み、カードと 34 商品で入る hub がずれていた。
        mm = age_min_months_from_article(raw)
        if mm is None:
            continue
        prev = index.get(str(asin))
        index[str(asin)] = mm if prev is None else min(prev, mm)
    return index


def build_brand_index(articles_dir: Path) -> dict[str, str]:
    """{asin: メーカーのキー} を返す。年齢 hub の同一メーカー上限に使う。

    表記ゆれ ("レゴ" / "レゴ(LEGO)" / "LEGO") は data/brand_taxonomy.yaml の
    canonical に寄せる。taxonomy に無いメーカーは canonical が全部「ノーブランド」
    になるので、そのまま使うと無関係なメーカー同士が 1 つの枠を食い合う。
    その場合は元の表記をキーにする。brand が空の商品は index に入れない
    (= 上限の対象外)。
    """
    index: dict[str, str] = {}
    if not articles_dir.exists():
        return index
    for path in sorted(articles_dir.glob("*.json")):
        if not _is_article_json(path):
            continue
        try:
            with path.open(encoding="utf-8") as f:
                raw = json.load(f)
        except (OSError, json.JSONDecodeError):
            continue
        product = raw.get("product") or {}
        asin = product.get("asin")
        brand = product.get("brand")
        if not asin or not isinstance(brand, str) or not brand.strip():
            continue
        nb = normalize_brand(brand)
        key = brand.strip().casefold() if nb.match_type == "unknown" else nb.canonical
        index.setdefault(str(asin), key)
    return index


def build_theme_text_index(articles_dir: Path) -> dict[str, str]:
    """{asin: 小文字結合テキスト} を返す。同一 ASIN 複数ファイルはテキスト union。"""
    index: dict[str, str] = {}
    if not articles_dir.exists():
        logger.warning("articles_dir does not exist: %s", articles_dir)
        return index
    for path in sorted(articles_dir.glob("*.json")):
        if not _is_article_json(path):
            continue
        try:
            with path.open(encoding="utf-8") as f:
                raw = json.load(f)
        except (OSError, json.JSONDecodeError):
            continue
        prod = raw.get("product") or {}
        asin = prod.get("asin")
        if not asin:
            continue
        parts: list[str] = [
            str(raw.get("title") or ""),
            str(prod.get("name") or ""),
            str(prod.get("name_full") or ""),
        ]
        parts += [str(x) for x in (raw.get("tags") or [])]
        parts += [str(x) for x in (raw.get("keywords") or [])]
        parts += [str(x) for x in (prod.get("features") or [])]
        parts += [str(x) for x in (prod.get("edu_domains") or [])]
        text = " ".join(parts).lower()
        index[str(asin)] = (index.get(str(asin), "") + " " + text).strip()
    return index


def _matches(text: str, theme: dict[str, Any]) -> bool:
    if any(kw in text for kw in theme.get("exclude", [])):
        return False
    for pattern in theme.get("ignore", []):
        text = re.sub(pattern, " ", text)
    if any(kw in text for kw in theme.get("include", [])):
        return True
    # all_of: 第 2 の合格経路。指定した全群それぞれで 1 語以上マッチしたら合格
    # (#3654 モンテッソーリ = 木製 AND 教具形態)。未指定テーマは従来どおり include のみ。
    all_of = theme.get("all_of")
    if all_of:
        return all(any(kw in text for kw in group) for group in all_of)
    return False


def build_hub(records, text_index, theme, *, top_n, min_ivs):
    """テーマにマッチする record を ivs_100 降順 (同点は安価優先) で top_n 束ねる。"""
    pool = []
    for rec in records:
        if rec.ivs_score is None or (rec.ivs_score < min_ivs):
            continue
        text = text_index.get(rec.asin)
        if not text or not _matches(text, theme):
            continue
        pool.append(rec)
    pool.sort(key=lambda r: (-(r.ivs_100 or 0), r.best_price or 10**9))
    return pool[:top_n]


def build_age_hub(records, min_months_index, hub, *, top_n, min_ivs,
                  brand_index=None, max_per_brand=None):
    """最小推奨年齢が [min_months, max_months) に入る record を ivs_100 降順で束ねる。

    同じ商品の別出品はテーマ特集と同じ dedupe_same_product で 1 件にし、空いた枠は次の候補で
    埋める (外れた方は全ラインナップ節に回る)。
    brand_index と max_per_brand (>0) を渡すと、同一メーカーの件数に上限をかける
    (_cap_per_brand)。省略時は上限なし。
    """
    lo, hi = hub["min_months"], hub["max_months"]
    pool = []
    for rec in records:
        if rec.ivs_score is None or (rec.ivs_score < min_ivs):
            continue
        mm = min_months_index.get(rec.asin)
        if mm is None or not (lo <= mm < hi):
            continue
        pool.append(rec)
    pool.sort(key=_rank_key)
    pool = dedupe_same_product(pool)
    if brand_index and max_per_brand and max_per_brand > 0:
        return _cap_per_brand(pool, brand_index, top_n, max_per_brand)
    return pool[:top_n]


def _rank_key(rec):
    return (-(rec.ivs_100 or 0), rec.best_price or 10**9)


def _cap_per_brand(pool, brand_index, top_n, max_per_brand):
    """スコア順の pool から、同一メーカー max_per_brand 件までで top_n 件選ぶ。

    上限を入れる前は、スコアが僅差で並ぶ 1 メーカーが上位を埋めていた
    (2026-10-12 実測: 3歳 hub の 24 件中 23 件がタカラトミー、2歳は 17 件がレゴ)。
    年齢 hub は「その年齢で何を選ぶか」を見比べる入口なので、メーカーを散らす。

    上限で外した商品だけでは top_n に届かないとき (メーカー数が少ない bucket) は、
    外した商品をスコア順に戻して埋める。件数を減らすより偏りを残す方を選ぶ。
    外れた商品は全ラインナップ節 (build_age_lineup) に回るのでリンクは失われない。
    """
    picked, held = [], []
    used: dict[str, int] = {}
    for rec in pool:
        if len(picked) >= top_n:
            break
        brand = brand_index.get(rec.asin)
        if brand is not None and used.get(brand, 0) >= max_per_brand:
            held.append(rec)
            continue
        if brand is not None:
            used[brand] = used.get(brand, 0) + 1
        picked.append(rec)
    if len(picked) < top_n:
        picked.extend(held[:top_n - len(picked)])
        picked.sort(key=_rank_key)
    return picked


def _xmas_lower_window(lo: int) -> int:
    """診断の lowerWindow と同じ。これより幼い対象年齢の物は物足りないので出さない。"""
    if lo < 24:
        return 12
    if lo < 72:
        return 24
    return 36


def xmas_score(rec, min_months: int | None, page: dict[str, Any]) -> float | None:
    """クリスマスページ 1 件の採点。None は「このページには出さない」。

    診断の scoreItem (プレゼント・〜10,000円・バランスよく) と同じ配点:
    年齢 (その年齢から 20 / 1 歳下から 14 / それより下 6) + 予算 (上限の 3 割以上 14 / 未満 7)
    + 知育スコア×0.45。対象年齢がその年齢より上の物と、価格が分からない物は出さない。
    """
    lo, hi = page["lo"], page["hi"]
    budget = page.get("budget", XMAS_BUDGET_MAX)
    price = rec.best_price
    if not isinstance(price, (int, float)) or price <= 0 or price > budget:
        return None
    if min_months is None:
        return None
    if "win" in page:
        # 学年のページ (#214 第 2 弾): 対象年齢の下限が窓に入る物だけ。core に入れば満点、
        # core より下は 1 段下げる。高学年 (core の下限 10 歳) は 8〜9 歳〜を減点する
        w_lo, w_hi = page["win"]
        c_lo, _ = page["core"]
        if min_months < w_lo or min_months > w_hi:
            return None
        if min_months >= c_lo:
            score = 20.0
        elif c_lo >= 120:
            score = XMAS_GRADE_PENALTY
        else:
            score = 14.0
    else:
        if min_months > hi:
            return None
        if min_months < lo - _xmas_lower_window(lo):
            return None
        if min_months >= lo:
            score = 20.0
        elif min_months >= lo - 12:
            score = 14.0
        else:
            score = 6.0
    score += 14 if price >= budget * 0.3 else 7
    score += (rec.ivs_100 or 0) * 0.45
    return score


def load_xmas_type_weights(path: Path = XMAS_TYPE_WEIGHTS_PATH) -> dict[str, dict[str, float]]:
    """{"3-boy": {遊びのタイプ: 0〜1}} (data/xmas_type_weights.json)。無ければ空 (タイプの加点なし)。

    比率は毎日計算しない (#214 5 章: 記事が 1〜2 本増えただけで順位が毎日入れ替わらないように)。
    月に 1 回 ``--write-xmas-type-weights`` で作り直す。
    """
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}
    out: dict[str, dict[str, float]] = {}
    for key, g in (raw.get("groups") or {}).items():
        if isinstance(g, dict) and isinstance(g.get("weights"), dict):
            out[key] = {str(k): float(v) for k, v in g["weights"].items() if isinstance(v, (int, float))}
    return out


def xmas_voice_groups(records, min_months_index, genders: dict[str, frozenset[str]],
                      types: dict[str, str | None], *, min_ivs: float) -> dict[str, dict[str, Any]]:
    """年齢 × 性別ごとに、そのページの候補で「その性別に贈った声」がある商品の遊びのタイプを数える。

    {"3-boy": {"voiced": 45, "types": {"vehicle": 20, ...}, "weights": {"vehicle": 1.0, ...}}}。
    weights は件数を最大の件数で割った値 (いちばん多いタイプ = 1.0)。声のある商品が
    XMAS_TYPE_MIN_VOICED 件未満の組は weights を空にする (タイプの加点を使わない)。
    """
    out: dict[str, dict[str, Any]] = {}
    for key, page in XMAS_PAGES.items():
        if page["kind"] != "gender":
            continue
        group = f"{page['age']}-{page['gender']}"
        counts: dict[str, int] = {}
        voiced = 0
        for rec in records:
            if rec.ivs_score is None or rec.ivs_score < min_ivs:
                continue
            if xmas_score(rec, min_months_index.get(rec.asin), page) is None:
                continue
            if page["gender"] not in genders.get(rec.asin, frozenset()):
                continue
            voiced += 1
            t = types.get(rec.asin)
            if t:
                counts[t] = counts.get(t, 0) + 1
        top = max(counts.values(), default=0)
        weights = ({k: round(v / top, 3) for k, v in counts.items()}
                   if voiced >= XMAS_TYPE_MIN_VOICED and top else {})
        out[group] = {"voiced": voiced,
                      "types": dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))),
                      "weights": weights}
    return out


def xmas_page_bonus(page: dict[str, Any], genders: dict[str, frozenset[str]], types: dict[str, str | None],
                    type_weights: dict[str, dict[str, float]]):
    """男の子・女の子のページの加点 (rec → 点)。それ以外のページは None。

    点 = その性別に贈った声がある (XMAS_VOICE_BONUS) + その年齢・性別で声が多い遊びのタイプ
    (XMAS_TYPE_BONUS_MAX × 比率)。タイプの加点は声の有無に関係なく付くが、声の加点の 3 分の 1 なので
    声の無い商品どうしの同点を分ける程度にとどまる。
    """
    if page.get("kind") != "gender":
        return None
    g = page["gender"]
    weights = type_weights.get(f"{page['age']}-{g}", {})

    def bonus(rec) -> float:
        b = XMAS_VOICE_BONUS if g in genders.get(rec.asin, frozenset()) else 0.0
        t = types.get(rec.asin)
        if t and weights:
            b += XMAS_TYPE_BONUS_MAX * weights.get(t, 0.0)
        return b
    return bonus


_NAME_KEY_DROP_RE = re.compile(r"[\s　・、。,.!！?？()（）「」『』【】\[\]\-—ー_/]")


def _name_key(name: str | None) -> str:
    """同じ商品の別出品をまとめるための名前キー (診断の nameKey と同じ考え方)。"""
    return _NAME_KEY_DROP_RE.sub("", unicodedata.normalize("NFKC", name or "").lower())


def _same_product(key: str, seen: list[str]) -> bool:
    """診断の sameProduct と同じ。一致か、6 文字以上の名前がもう一方に含まれていれば同じ商品。"""
    if len(key) < 4:
        return False
    for s in seen:
        if len(s) < 4:
            continue
        if s == key or (len(s) >= 6 and s in key) or (len(key) >= 6 and key in s):
            return True
    return False


# 名前の判定では拾えない同じ商品の別出品 (色違いで名前の途中の語が違うもの)。
# 商品ページで色以外が同じと確かめた ASIN の組だけを書く。
SAME_PRODUCT_ASINS: tuple[frozenset[str], ...] = (
    frozenset({"B0D2CKNQWY", "B0GBTC7MJV"}),  # 4WAY バイリンガル・ピアノジム (ブルー / ピンク)
)


def dedupe_same_product(pool):
    """スコア順の pool から、同じ商品の別出品 (名前がほぼ同じ・ASIN 違い) を除く。

    先に出てくる (スコアの高い) 方を残す。テーマ特集の上位と節に同じ商品が 2 回並ばないように
    (2026-12-03 の実データでテーマ全体で 10 件あった)。判定は _same_product と
    SAME_PRODUCT_ASINS に従う。
    """
    kept, seen = [], []
    seen_groups: set[frozenset[str]] = set()
    for rec in pool:
        key = _name_key(rec.name)
        group = next((g for g in SAME_PRODUCT_ASINS if rec.asin in g), None)
        if (group is not None and group in seen_groups) or _same_product(key, seen):
            continue
        if group is not None:
            seen_groups.add(group)
        seen.append(key)
        kept.append(rec)
    return kept


def select_xmas_items(records, min_months_index, brand_index, page, *, min_ivs,
                      hub_top: set[str] | frozenset[str] = frozenset(),
                      top_n: int = XMAS_TOP_N, bonus=None, exclude=None,
                      caps: list[tuple[set[str] | frozenset[str], int]] | None = None):
    """クリスマスページの候補を採点順に top_n 件選ぶ。

    - 同じ商品の別出品 (名前がほぼ同じ) は 1 件にする
    - 同じメーカーは XMAS_MAX_PER_BRAND 件まで (届かないときだけ戻して埋める)
    - 年齢 hub の上位 (hub_top) からは XMAS_MAX_FROM_HUB 件まで。年齢 hub と同じ商品が
      並ぶだけのページにしないため。2026-11-14 の実データでは、この上限なしだと
      0歳・2歳・3歳が年齢 hub と 67〜83% 同じになり、歯止め (6 割) で作られなかった
    - bonus (rec → 点): 男の子・女の子のページの加点 (xmas_page_bonus)。exclude (rec → bool): 候補から外す
    - caps [(ASIN の集合, 上限)]: その集合から選ぶ件数の上限。同じ年齢の男女のページどうしを
      5 割未満にする (#214 第 2 弾)。hub_top と同じく、外した商品の別出品も載せない
    """
    brand_index = brand_index or {}
    limits = [(hub_top, XMAS_MAX_FROM_HUB)] + list(caps or [])
    scored = []
    for rec in records:
        if rec.ivs_score is None or rec.ivs_score < min_ivs:
            continue
        if exclude is not None and exclude(rec):
            continue
        s = xmas_score(rec, min_months_index.get(rec.asin), page)
        if s is not None:
            if bonus is not None:
                s += bonus(rec)
            scored.append((s, rec))
    scored.sort(key=lambda x: (-x[0], -(x[1].ivs_100 or 0), x[1].best_price or 10**9, x[1].asin))
    order = {rec.asin: pos for pos, (_, rec) in enumerate(scored)}
    picked, held, seen = [], [], []
    used: dict[str, int] = {}
    taken = [0] * len(limits)

    def over_limit(rec) -> bool:
        return any(rec.asin in s and taken[i] >= cap for i, (s, cap) in enumerate(limits))

    def take(rec) -> None:
        for i, (s, _) in enumerate(limits):
            if rec.asin in s:
                taken[i] += 1
        picked.append(rec)

    for _, rec in scored:
        if len(picked) >= top_n:
            break
        key = _name_key(rec.name)
        if _same_product(key, seen):
            continue
        # 年齢 hub の上限で外す商品の名前も seen に残す。その別出品 (ASIN 違い) を
        # 代わりに載せると、年齢 hub と同じ商品が並ぶことになるため
        seen.append(key)
        if over_limit(rec):
            continue
        brand = brand_index.get(rec.asin)
        if brand is not None and used.get(brand, 0) >= XMAS_MAX_PER_BRAND:
            held.append(rec)
            continue
        if brand is not None:
            used[brand] = used.get(brand, 0) + 1
        take(rec)
    for rec in held:
        if len(picked) >= top_n:
            break
        if over_limit(rec):
            continue
        take(rec)
    picked.sort(key=lambda r: order[r.asin])
    return picked


def demote_other_gender(items, genders: dict[str, frozenset[str]], gender: str, top: int = 3):
    """もう一方の性別にだけ声がある商品を、上位 top 件から外して top+1 位以降へ送る (#214 5 章)。

    並び替えは楽天ランキングの優先 (prioritize_ranked) の後にかける。順位の上の方にある、
    もう一方の性別への贈り物の声しかない商品を「男の子に」の答えとして見せないため。
    """
    other = "girl" if gender == "boy" else "boy"
    head, moved = [], []
    for rec in items:
        if len(head) < top and genders.get(rec.asin, frozenset()) == frozenset({other}):
            moved.append(rec)
        elif len(head) < top:
            head.append(rec)
        else:
            break
    rest = [r for r in items if r not in head and r not in moved]
    return head + moved + rest


def _overlap_ratio(asins: list[str], other: set[str]) -> float:
    """asins のうち other にも入っている割合 (asins が空なら 0)。"""
    if not asins:
        return 0.0
    return sum(1 for a in asins if a in other) / len(asins)


def _xmas_pair(page: dict[str, Any], other: dict[str, Any]) -> bool:
    """同じ年齢の男の子・女の子・男女共通のページどうしか (5 割未満の歯止めの対象)。"""
    kinds = {page.get("kind"), other.get("kind")}
    return (page.get("age") == other.get("age") and kinds <= {"age", "gender"}
            and "gender" in kinds)


def build_xmas_pages(records, min_months_index, brand_index, hub_tops: dict[str, set[str]],
                     *, min_ivs: float, genders: dict[str, frozenset[str]] | None = None,
                     types: dict[str, str | None] | None = None,
                     type_weights: dict[str, dict[str, float]] | None = None):
    """XMAS_PAGES を順に選び、歯止めを通ったページだけ返す (小学生のまとめ kind=school は除く)。

    歯止め (navi-brain#166 F10 の設計):
      1. XMAS_MIN_ITEMS 件に届かない → 作らない。男の子・女の子のページは、その性別に贈った声のある商品が
         XMAS_GENDER_MIN_VOICED 件に届かなくても作らない
      2. 同じ年齢の年齢 hub の上位 XMAS_HUB_COMPARE_N 件と XMAS_OVERLAP_MAX 以上同じ → 作らない
      3. 先に作ると決めたクリスマスページと XMAS_OVERLAP_MAX 以上同じ → 作らない。
         同じ年齢の男の子・女の子・男女共通のページどうしは XMAS_PAIR_OVERLAP_MAX (#214 第 2 弾)。
         選ぶときにも、先に作ったページから XMAS_PAIR_SHARED_MAX 件までに抑えてある
    男女共通のページ (3〜5 歳) は、作った男女のページの性別にだけ声がある商品を候補から外す
    (男女のページとの差を付ける。#214 3 章)。
    戻り値は ({key: items}, {key: 作らない理由})。
    """
    genders = genders or {}
    types = types or {}
    type_weights = type_weights or {}
    accepted: dict[str, list] = {}
    skipped: dict[str, str] = {}
    for key, page in XMAS_PAGES.items():
        if page["kind"] == "school":
            continue
        caps = [({r.asin for r in accepted[k]}, XMAS_PAIR_SHARED_MAX)
                for k in accepted if _xmas_pair(page, XMAS_PAGES[k])]
        # 隣の年齢の同じ性別のページ: その性別に贈った声のある商品は年齢をまたいで少ないので、
        # 抑えないと 4 歳の男の子が 3 歳の男の子と 6〜8 割同じになり歯止め 3 で作られない (2026-12-02 実測)
        caps += [({r.asin for r in accepted[k]}, XMAS_ADJ_SHARED_MAX) for k in accepted
                 if page["kind"] == "gender" and XMAS_PAGES[k]["kind"] == "gender"
                 and XMAS_PAGES[k]["gender"] == page["gender"]]
        exclude = None
        # 作った男女のページの性別だけ: 男の子のページを作らなかった年齢では、男の子にだけ声がある商品も
        # 男女共通のページに残す (どのページにも載らなくなるのを防ぐ)
        built = {XMAS_PAGES[k]["gender"] for k in accepted
                 if XMAS_PAGES[k]["kind"] == "gender" and XMAS_PAGES[k]["age"] == page["age"]}
        if page["kind"] == "age" and built:
            def exclude(rec, _g=genders, _built=built):
                g = _g.get(rec.asin, frozenset())
                return len(g) == 1 and next(iter(g)) in _built
        items = select_xmas_items(records, min_months_index, brand_index, page, min_ivs=min_ivs,
                                  hub_top=hub_tops.get(page["hub"], set()), caps=caps,
                                  bonus=xmas_page_bonus(page, genders, types, type_weights),
                                  exclude=exclude)
        asins = [r.asin for r in items]
        if len(items) < XMAS_MIN_ITEMS:
            skipped[key] = f"too_few: {len(items)} < {XMAS_MIN_ITEMS}"
            continue
        if page["kind"] == "gender":
            # 声のある商品が少ないと、男女共通のページと同じ選び方の別ページになるだけなので作らない。
            # 男女のページを先に選ぶので、作らなければ男女共通のページはこれまでどおり選べる
            voiced = sum(1 for r in items if page["gender"] in genders.get(r.asin, frozenset()))
            if voiced < XMAS_GENDER_MIN_VOICED:
                skipped[key] = f"too_few_voiced: {voiced} < {XMAS_GENDER_MIN_VOICED}"
                continue
        hub_ratio = _overlap_ratio(asins, hub_tops.get(page["hub"], set()))
        if hub_ratio >= XMAS_OVERLAP_MAX:
            skipped[key] = f"overlap_hub: {page['hub']} {hub_ratio:.0%}"
            continue
        reason = ""
        for other_key, other_items in accepted.items():
            ratio = _overlap_ratio(asins, {r.asin for r in other_items})
            limit = XMAS_PAIR_OVERLAP_MAX if _xmas_pair(page, XMAS_PAGES[other_key]) else XMAS_OVERLAP_MAX
            if ratio >= limit:
                reason = f"overlap_xmas: {other_key} {ratio:.0%}"
                break
        if reason:
            skipped[key] = reason
            continue
        accepted[key] = items
        logger.info("%s (%s): %d items, overlap with %s top%d = %.0f%%", key, page["label"],
                    len(items), page["hub"], XMAS_HUB_COMPARE_N, hub_ratio * 100)
    for key, reason in skipped.items():
        logger.warning("%s: not built (%s)", key, reason)
    return accepted, skipped


def build_birthday_pages(records, min_months_index, brand_index, hub_tops: dict[str, set[str]],
                         xmas_items: dict[str, set[str]], *, min_ivs: float):
    """BDAY_PAGES を順に選び、歯止めを通ったページだけ返す。歯止めはクリスマスページと同じ考え方:

      1. XMAS_MIN_ITEMS 件に届かない → 作らない
      2. 同じ年齢の年齢 hub の上位と XMAS_OVERLAP_MAX 以上同じ → 作らない
      3. 先に作ると決めた誕生日ページ・同じ年齢のクリスマスページと XMAS_OVERLAP_MAX 以上同じ → 作らない
         (クリスマスページからは選ぶときに BDAY_XMAS_SHARED_MAX 件までに抑えてある)
    xmas_items: {クリスマスページのキー: 作ったページの ASIN}。戻り値は ({key: items}, {key: 理由})。
    """
    accepted: dict[str, list] = {}
    skipped: dict[str, str] = {}
    for key, page in BDAY_PAGES.items():
        xmas = xmas_items.get(page.get("xmas", ""), set())
        caps = [(xmas, BDAY_XMAS_SHARED_MAX)] if xmas else []
        items = select_xmas_items(records, min_months_index, brand_index, page, min_ivs=min_ivs,
                                  hub_top=hub_tops.get(page["hub"], set()), caps=caps)
        asins = [r.asin for r in items]
        if len(items) < XMAS_MIN_ITEMS:
            skipped[key] = f"too_few: {len(items)} < {XMAS_MIN_ITEMS}"
            continue
        hub_ratio = _overlap_ratio(asins, hub_tops.get(page["hub"], set()))
        if hub_ratio >= XMAS_OVERLAP_MAX:
            skipped[key] = f"overlap_hub: {page['hub']} {hub_ratio:.0%}"
            continue
        others = [(page["xmas"], xmas)] if xmas else []
        others += [(k, {r.asin for r in v}) for k, v in accepted.items()]
        reason = ""
        for other_key, other in others:
            ratio = _overlap_ratio(asins, other)
            if ratio >= XMAS_OVERLAP_MAX:
                reason = f"overlap: {other_key} {ratio:.0%}"
                break
        if reason:
            skipped[key] = reason
            continue
        accepted[key] = items
        logger.info("%s (%s): %d items, overlap with %s top%d = %.0f%%", key, page["label"],
                    len(items), page["hub"], XMAS_HUB_COMPARE_N, hub_ratio * 100)
    for key, reason in skipped.items():
        logger.warning("%s: not built (%s)", key, reason)
    return accepted, skipped


def build_age_lineup(records, min_months_index, hub, exclude_asins):
    """年齢hub の全ラインナップ節 (#2687 Slice A) 用に bucket 全 member を返す。

    build_age_hub と異なり **min_ivs ゲートを適用しない** (低スコア長尾も網羅する
    = crawl discovery が目的)。top-24 curated (``exclude_asins``) を除いた残りを
    ivs_100 降順 (同点は best_price 昇順) で返す。discontinued フラグ (旧
    ``is_purchase_unavailable`` 相当) は ArticleRecord に無いため適用しない
    (対象は live 記事のみなので許容)。
    """
    lo, hi = hub["min_months"], hub["max_months"]
    pool = []
    for rec in records:
        if rec.asin in exclude_asins:
            continue
        mm = min_months_index.get(rec.asin)
        if mm is None or not (lo <= mm < hi):
            continue
        pool.append(rec)
    pool.sort(key=lambda r: (-(r.ivs_100 or 0), r.best_price or 10**9))
    return pool


def _pick_band(pool, per_band: int):
    """スコア順の pool から per_band 件選ぶ。同じ帯ではメーカーを散らす。

    メーカーの重複を避けて埋まらないときは、外した商品をスコア順に戻して埋める。
    メーカーが分からない商品 (brand=None) は重複の対象にしない。
    """
    picked, held, seen = [], [], set()
    for rec in pool:
        if len(picked) >= per_band:
            break
        brand = (rec.brand or "").strip().casefold()
        if brand and brand in seen:
            held.append(rec)
            continue
        if brand:
            seen.add(brand)
        picked.append(rec)
    if len(picked) < per_band:
        picked.extend(held[:per_band - len(picked)])
        picked.sort(key=_rank_key)
    return picked


def _compare_entry(rec, age_min_months: int | None) -> dict[str, Any]:
    return {
        "asin": rec.asin,
        "name": rec.name,
        "url_internal": f"/products/{rec.asin.lower()}/",
        # 表の中の小さな画像 (どの商品か一目で分かるように)。カードと同じ画像
        "image": rec.image,
        "reason": rec.reason,
        # 表の年齢はカードと同じ値 (rec.age_min_months) を出す。無ければ hub の読み。
        "age_min_months": rec.age_min_months if rec.age_min_months is not None else age_min_months,
        "best_price": rec.best_price,
        "best_platform": rec.best_platform,
        "ivs_100": rec.ivs_100,
        # キャラクター別ページの比較表が行ごとに出す「Amazon で見る」用 (navi-brain#211)
        "amazon_url": rec.amazon_url,
    }


def build_compare_section(records, min_months_index, lo: int, hi: int, *,
                          min_ivs: float, per_band: int = COMPARE_PER_BAND,
                          min_items: int = COMPARE_MIN_ITEMS) -> dict[str, Any] | None:
    """最小推奨年齢が [lo, hi) の商品を予算の帯に分け、帯ごとに知育スコア順で選ぶ。

    価格は overlay_current_prices で日次観測に上書き済みの best_price を使う
    (記事 JSON の凍結した価格は使わない)。価格が無い・最新観測で購入不可の
    商品は入れない (/cospa/ と同じ在庫ガード)。該当の無い帯は出さず、
    全体が min_items 未満なら None (= 表を出さない)。
    """
    pool = []
    for rec in records:
        if rec.ivs_score is None or rec.ivs_score < min_ivs or rec.ivs_100 is None:
            continue
        if rec.best_price is None or rec.best_price <= 0:
            continue
        if price_overlay.is_explicitly_unavailable(rec.availability):
            continue
        mm = min_months_index.get(rec.asin)
        if mm is None or not (lo <= mm < hi):
            continue
        pool.append(rec)
    pool.sort(key=_rank_key)
    bands = []
    total = 0
    for band in COMPARE_BANDS:
        in_band = [r for r in pool
                   if band["price_min"] <= r.best_price <= band["price_max"]]
        picked = _pick_band(in_band, per_band)
        if not picked:
            continue
        total += len(picked)
        bands.append({
            "key": band["key"],
            "label": band["label"],
            "items": [_compare_entry(r, min_months_index.get(r.asin)) for r in picked],
        })
    if total < min_items:
        return None
    return {"count": total, "bands": bands}


def build_compare_table(records, min_months_index, hub, *, min_ivs: float,
                        per_band: int = COMPARE_PER_BAND,
                        min_items: int = COMPARE_MIN_ITEMS) -> dict[str, Any] | None:
    """年齢 hub 冒頭の予算別比較表 (#165 T8)。節ごとに build_compare_section。

    hub に compare_sections があれば (4〜5 歳) その節に分け、無ければ hub の年齢幅で
    1 節にする。件数の足りない節は落とし、節が 1 つも残らなければ None。
    """
    specs = hub.get("compare_sections") or [
        {"key": None, "label": None,
         "min_months": hub["min_months"], "max_months": hub["max_months"]},
    ]
    sections = []
    for spec in specs:
        sec = build_compare_section(records, min_months_index,
                                    spec["min_months"], spec["max_months"],
                                    min_ivs=min_ivs, per_band=per_band,
                                    min_items=min_items)
        if sec is None:
            continue
        sections.append({"key": spec["key"], "label": spec["label"], **sec})
    if not sections:
        return None
    return {"sections": sections}


def _lineup_entry(rec, age_min_months: int | None) -> dict[str, Any]:
    """全ラインナップ節用の最小 payload (カード用の重い項目は持たない)。"""
    return {
        "asin": rec.asin,
        "name": rec.name,
        "url_internal": f"/products/{rec.asin.lower()}/",
        "ivs_100": rec.ivs_100,
        "age_min_months": age_min_months,
    }


def serialize_hub(items, theme_key: str, generated_at: str,
                   *, lineup: list[dict[str, Any]] | None = None,
                   compare_table: dict[str, Any] | None = None) -> dict[str, Any]:
    payload_items = [
        _record_to_payload_common(rec, idx) for idx, rec in enumerate(items, start=1)
    ]
    for rec, item in zip(items, payload_items):
        if getattr(rec, "rank_days_30", 0) > 0:
            item["rank_days_30"] = rec.rank_days_30
            item["best_rank_30"] = rec.best_rank_30
    payload: dict[str, Any] = {
        "generated_at": generated_at,
        "type": theme_key,
        "count": len(payload_items),
        "items": payload_items,
    }
    if lineup is not None:
        payload["lineup"] = lineup
    if compare_table is not None:
        payload["compare_table"] = compare_table
    return payload


# テーマ hub の「年齢で選ぶ」「遊び方で選ぶ」(navi-brain#211 L2 のレビュー: 導入文は年齢・遊び方で
# 選べと言うのに、並びがスコア順だけだった)。キャラクターのページ (ip_hubs) と同じ区切り・同じカード。
THEME_SECTION_MIN = 2         # 節に入れる商品がこれ未満の区切りは出さない (1 件では選び分けにならない)
THEME_AGE_SECTION_MAX = 4     # 年齢の節に並べる件数
THEME_TYPE_SECTION_MAX = 4    # 遊び方の節に並べる件数 (カードの列 4 列・スマホ 2 列に揃える)
THEME_TYPE_SECTIONS_MAX = 5   # 遊び方の節の数 (多い順)
THEME_TYPE_COVER_MAX = 0.8    # テーマの 8 割以上に付く種類は節にしない (プログラミングの「科学・プログラミング」)
THEME_KINDS_MIN = 2           # 区切りがこれ未満なら、その観点の節ごと出さない


# navi-brain#218 T3: /craft-science-toys/ の夏の節 (7〜8 月だけ出る。feature.html) の区分け。
# 商品名で分け、どちらの語も無ければ理由の「工作」で工作に入れる。分からないものは節に載せない
# (下のランキングには残る)。「発電組立キット」のように両方に当たる物は実験を先に取る
CRAFT_SUMMER_EXPERIMENT = re.compile(r"実験|科学|サイエンス|エレクトロニクス|発電|Circuits|スライム|水だんご|水族館|トルネード")
CRAFT_SUMMER_CRAFT = re.compile(r"工作|クラフト|制作|デコレーション|ランタン|組立|まちのくるま")
CRAFT_SUMMER_MAX = 6  # 区分けごとの件数 (順位の高い順)


def craft_summer_groups(items) -> dict[str, list[str]]:
    """ランキングの商品を「実験キット」「工作キット」に分け、それぞれ ASIN を順位順に返す。"""
    groups: dict[str, list[str]] = {"experiment": [], "craft": []}
    for rec in items:
        name = rec.name or ""
        if CRAFT_SUMMER_EXPERIMENT.search(name):
            key = "experiment"
        elif CRAFT_SUMMER_CRAFT.search(name) or "工作" in (rec.reason or ""):
            key = "craft"
        else:
            continue
        if len(groups[key]) < CRAFT_SUMMER_MAX:
            groups[key].append(rec.asin)
    return groups


def theme_sections(pool, mm_index: dict[str, int], types_of: dict[str, list[str]]) -> dict[str, list]:
    """テーマ hub の ``{"age_sections": [...], "type_sections": [...]}``。

    ``pool`` はテーマに当たりスコアの条件を満たす商品全部 (スコア順)。各節の商品は ip_hubs._brief と
    同じ形 (ip_card.html で描く)。count はその区切りの商品数。
    """
    import ip_hubs as iph
    import toy_type

    def age_of(rec):
        return rec.age_min_months if rec.age_min_months is not None else mm_index.get(rec.asin)

    ages = []
    for bkey, label, _lo, _hi in iph.AGE_BUCKETS:
        members = [r for r in pool if iph._bucket(age_of(r)) == bkey]
        if len(members) < THEME_SECTION_MIN:
            continue
        ages.append({"key": bkey, "label": label, "count": len(members),
                     "items": [iph._brief(r, age_of(r), types_of.get(r.asin, []))
                               for r in members[:THEME_AGE_SECTION_MAX]]})
    from collections import Counter
    counts = Counter(t for r in pool for t in types_of.get(r.asin, []))
    types = []
    for tkey, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
        if n < THEME_SECTION_MIN or (pool and n / len(pool) >= THEME_TYPE_COVER_MAX):
            continue
        members = [r for r in pool if tkey in types_of.get(r.asin, [])]
        types.append({"key": tkey, "label": toy_type.label(tkey), "count": n,
                      "items": [iph._brief(r, age_of(r), types_of.get(r.asin, []))
                                for r in members[:THEME_TYPE_SECTION_MAX]]})
        if len(types) >= THEME_TYPE_SECTIONS_MAX:
            break
    return {"age_sections": ages if len(ages) >= THEME_KINDS_MIN else [],
            "type_sections": types if len(types) >= THEME_KINDS_MIN else []}


def _write_hub(out_hugo: Path, key: str, items, generated_at: str,
               counts: dict[str, int], label: str,
               *, lineup: list[dict[str, Any]] | None = None,
               compare_table: dict[str, Any] | None = None,
               extra: dict[str, Any] | None = None) -> None:
    payload = serialize_hub(items, key, generated_at, lineup=lineup,
                            compare_table=compare_table)
    if extra:
        payload.update(extra)
    (out_hugo / f"{key}.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    counts[key] = len(items)
    logger.info("%s (%s): %d items", key, label, len(items))


def _write_hub_index(out_hugo: Path, entries: list[dict[str, str]]) -> None:
    """info hub 集合の単一 source of truth (#2687 Slice C)。

    生成した全 info hub (THEMES + AGE_HUBS) の ``[{key, label, url}]`` を
    平坦な JSON 配列で書く。hugo/layouts/partials/hub_siblings.html が
    ``site.Data.features.hub_index`` として直接 range する。
    """
    (out_hugo / "hub_index.json").write_text(
        json.dumps(entries, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    logger.info("hub_index: %d hubs", len(entries))


def run(articles_dir: Path, out_hugo: Path, *, top_n: int, min_ivs: float,
        themes: list[str], age_hubs: list[str] | None = None,
        per_asin_dir: Path | None = None,
        raw_root: Path | None = None,
        age_max_per_brand: int = 0, history_path: Path | None = None,
        today: date | None = None, xmas: bool = True, birthday: bool = True, family_games: bool = True,
        indoor_play: bool = True, magnet_blocks: bool = True,
        ip_hubs: list[str] | None = None,
        narrative_dir: Path | None = None,
        price_watch_dir: Path | None = None,
        price_history_dir: Path | None = None) -> dict[str, int]:
    records = _dedupe_by_asin(load_articles(articles_dir))
    # #2812: カード画像も記事ページと同じ amazon.json の検証済み画像に揃える。
    logger.info("amazon image overlay: %d replaced",
                overlay_amazon_images(records, per_asin_dir))
    # #4007: hub カードも記事ページ・/deals/ /cospa/ と同じ日次観測の価格を出す。
    # per_asin_dir=None のときは price_overlay の既定 (data/raw/per_asin) を使う。
    # raw_root を渡すと楽天/Yahoo も matched JSON で更新する (follow-up 1)。
    stats = overlay_current_prices(records, per_asin_dir, raw_root=raw_root)
    logger.info("price_overlay: %d price_watch / %d per_asin / %d no observation",
                stats["price_watch"], stats["per_asin"], stats["none"])
    logger.info(
        "market_prices: %d rakuten / %d yahoo updated from matched JSON, "
        "%d extreme outlier dropped",
        stats["market_rakuten"], stats["market_yahoo"], stats["market_extreme_dropped"],
    )
    generated_at = _now_iso()
    ranking_history = load_rank_history(history_path or Path("hugo/data/ranking/history.json"))
    out_hugo.mkdir(parents=True, exist_ok=True)
    counts: dict[str, int] = {}
    hub_index: list[dict[str, str]] = []
    theme_raw = None
    if themes:
        text_index = build_theme_text_index(articles_dir)
        import ip_hubs as iph
        import toy_type
        theme_mm = build_min_months_index(articles_dir)
        theme_raw = iph.load_raw_articles(articles_dir)
        theme_per_asin = per_asin_dir or Path("data/raw/per_asin")
        types_cache: dict[str, list[str]] = {}  # 1 商品が複数のテーマに入るので amazon.json は 1 回だけ読む
        theme_brands: dict[str, str] | None = None

        def _types(asin: str) -> list[str]:
            if asin not in types_cache:
                types_cache[asin] = toy_type.classify_article(theme_raw.get(asin) or {},
                                                              iph._amazon_item(theme_per_asin, asin))
            return types_cache[asin]
        for key in themes:
            theme = THEMES[key]
            # テーマ個別 min_ivs があれば優先 (#3654 montessori=3.4)。
            theme_min_ivs = theme.get("min_ivs", min_ivs)
            pool = dedupe_same_product(build_hub(records, text_index, theme,
                                                 top_n=len(records), min_ivs=theme_min_ivs))
            cap = theme.get("max_per_brand")
            if cap:
                if theme_brands is None:
                    theme_brands = build_brand_index(articles_dir)
                top = _cap_per_brand(pool, theme_brands, top_n, cap)
            else:
                top = pool[:top_n]
            items = prioritize_ranked(top, ranking_history, today)
            types_of = {r.asin: _types(r.asin) for r in pool}
            extra = theme_sections(pool, theme_mm, types_of)
            if key == "craft-science":
                extra["summer"] = craft_summer_groups(items)
            if cap:
                extra["max_per_brand"] = cap  # 一覧の注記に使う (feature.html)
            _write_hub(out_hugo, key, items, generated_at, counts, theme["label"],
                       extra=extra)
            hub_index.append({"key": key, "label": theme["label"],
                              "url": f"/{key}-toys/"})
    mm_index = build_min_months_index(articles_dir) if age_hubs else None
    age_brand_index = build_brand_index(articles_dir) if age_hubs and age_max_per_brand > 0 else None
    age_tops: dict[str, set[str]] = {}
    if age_hubs:
        for key in age_hubs:
            hub = AGE_HUBS[key]
            items = build_age_hub(records, mm_index, hub,
                                  top_n=top_n, min_ivs=min_ivs,
                                  brand_index=age_brand_index,
                                  max_per_brand=age_max_per_brand)
            items = prioritize_ranked(items, ranking_history, today)
            # クリスマスページの歯止めは、実際に載る年齢 hub の上位と比べる
            # (配信ビルドは --top-n 24 なので XMAS_HUB_COMPARE_N と同じ件数になる)
            age_tops[key] = {r.asin for r in items[:XMAS_HUB_COMPARE_N]}
            lineup_recs = build_age_lineup(
                records, mm_index, hub, exclude_asins={r.asin for r in items})
            lineup = [_lineup_entry(r, mm_index.get(r.asin)) for r in lineup_recs]
            compare_table = build_compare_table(records, mm_index, hub, min_ivs=min_ivs)
            _write_hub(out_hugo, key, items, generated_at, counts, hub["label"],
                      lineup=lineup, compare_table=compare_table)
            hub_index.append({"key": key, "label": hub["label"],
                              "url": f"/toys-{key}/"})
    # navi-brain#166 F15: 新着棚は年齢 hub の生成有無にかかわらず毎回出力する。
    if mm_index is None:
        mm_index = build_min_months_index(articles_dir)
    new_brand_index = age_brand_index if age_brand_index is not None else build_brand_index(articles_dir)
    top_items = select_new_arrivals(records, ranking_history, mm_index, new_brand_index, today=today)
    top_payload = _new_arrivals_payload(top_items) if len(top_items) >= NEW_ARRIVAL_MIN else []
    age_payload = {}
    for key, hub in AGE_HUBS.items():
        lo = max(0, hub["min_months"] - NEW_ARRIVAL_AGE_LOOKBACK_MONTHS)
        selected = select_new_arrivals(records, ranking_history, mm_index, new_brand_index,
                                       today=today, age_range=(lo, hub["max_months"]))
        if len(selected) >= NEW_ARRIVAL_MIN:
            age_payload[key] = _new_arrivals_payload(selected)
    (out_hugo / "new_arrivals.json").write_text(json.dumps({
        "generated_at": generated_at, "window_days": NEW_ARRIVAL_WINDOW_DAYS,
        "top": top_payload, "age": age_payload,
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    counts["new_arrivals_top"] = len(top_payload)
    raw_index = theme_raw  # テーマの節で読んだ記事 JSON を使い回す (全記事の 2 回読みを避ける)
    if raw_index is None and (xmas or birthday or ip_hubs or family_games or indoor_play or magnet_blocks):
        import ip_hubs as iph
        raw_index = iph.load_raw_articles(articles_dir)
    xmas_ordered: dict[str, list] = {}
    if xmas:
        xmas_ordered = _write_xmas_pages(records, mm_index, new_brand_index, age_tops, out_hugo, generated_at,
                          counts, min_ivs=min_ivs, age_max_per_brand=age_max_per_brand,
                          ranking_history=ranking_history, today=today, raw_index=raw_index,
                          price_watch_dir=price_watch_dir, price_history_dir=price_history_dir,
                          raw_root=raw_root)
    if birthday:
        _write_birthday_pages(records, mm_index, new_brand_index, age_tops, out_hugo, generated_at,
                              counts, min_ivs=min_ivs, age_max_per_brand=age_max_per_brand,
                              ranking_history=ranking_history, today=today, xmas_ordered=xmas_ordered,
                              raw_index=raw_index, price_watch_dir=price_watch_dir,
                              price_history_dir=price_history_dir, raw_root=raw_root)
    if family_games:
        _write_family_games(records, mm_index, new_brand_index, out_hugo, generated_at, counts,
                            min_ivs=min_ivs, ranking_history=ranking_history, today=today,
                            raw_index=raw_index, price_watch_dir=price_watch_dir,
                            price_history_dir=price_history_dir, raw_root=raw_root,
                            per_asin_dir=per_asin_dir)
    if indoor_play or magnet_blocks:
        # navi-brain#218: 種類・形ごとに仕様で比べるページ (作りが同じなので書き出しは共用)
        import indoor_play_page
        import magnet_blocks_page
        for on, module, section in ((indoor_play, indoor_play_page, "indoor_page"),
                                    (magnet_blocks, magnet_blocks_page, "magnet_page")):
            if on:
                _write_kind_page(module, section, records, mm_index, out_hugo, generated_at, counts,
                                 ranking_history=ranking_history, today=today, raw_index=raw_index,
                                 price_watch_dir=price_watch_dir, price_history_dir=price_history_dir,
                                 raw_root=raw_root, per_asin_dir=per_asin_dir)
    if family_games:
        # navi-brain#211 R2: シリーズの型違いを比べるページ (scripts/series_compare.py)。
        # hub_index には入れない (/family-games/ と同じ。ハブどうしの相互リンクを押し出さない)
        import series_compare
        series_compare.build_pages(records, raw_index, mm_index or build_min_months_index(articles_dir),
                                   out_hugo, per_asin_dir=per_asin_dir or Path("data/raw/per_asin"),
                                   generated_at=generated_at, counts=counts, log=logger)
    if ip_hubs:
        if mm_index is None:
            mm_index = build_min_months_index(articles_dir)
        hub_index += _write_ip_hubs(records, articles_dir, mm_index, out_hugo, generated_at, counts,
                                    ip_hubs, per_asin_dir=per_asin_dir or Path("data/raw/per_asin"),
                                    narrative_dir=narrative_dir, min_ivs=min_ivs, raw_index=raw_index)
    if themes or age_hubs or ip_hubs:
        _write_hub_index(out_hugo, hub_index)
    return counts


def _write_ip_hubs(records, articles_dir: Path, mm_index, out_hugo: Path, generated_at: str,
                   counts: dict[str, int], keys: list[str], *, per_asin_dir: Path,
                   narrative_dir: Path | None, min_ivs: float,
                   raw_index: dict[str, dict[str, Any]] | None = None) -> list[dict[str, str]]:
    """navi-brain#211: キャラクター別の束ねページ (scripts/ip_hubs.py)。hub_index の行を返す。"""
    import ip_hubs as iph
    if raw_index is None:
        raw_index = iph.load_raw_articles(articles_dir)

    def compare_builder(pool):
        # 年齢 hub と同じ予算別の比較表。キャラクターのページは年齢で切らず全年齢で 1 節
        sec = build_compare_section(pool, mm_index, 0, 216, min_ivs=iph.IP_MIN_IVS)
        return {"sections": [{"key": None, "label": None, **sec}]} if sec else None

    rows = []
    for key in keys:
        top, extra = iph.build_ip_payload(
            key, records, raw_index, mm_index, per_asin_dir=per_asin_dir,
            narrative_dir=narrative_dir or iph.NARRATIVE_DIR, compare_builder=compare_builder)
        payload = serialize_hub(top, key, generated_at)
        payload.update(extra)
        (out_hugo / f"{key}.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        counts[key] = len(top)
        logger.info("%s (%s): %d items / %d articles, narrative=%s", key, extra["label"], len(top),
                    extra["stats"]["articles"], "narrative" in extra)
        if top:
            rows.append({"key": key, "label": extra["label"], "url": iph.IP_HUBS[key]["url"]})
    return rows


def _xmas_characters_of():
    """記事 JSON → そのキャラクター別ページの [(呼び名, URL)] を返す関数 (FAQ「キャラクターのおもちゃでもいい？」用)。"""
    import ip_hubs as iph
    terms = iph.load_character_terms()
    hubs = [(h["label"], h["url"], (h["character"], *terms.get(h["character"], ())))
            for h in iph.IP_HUBS.values()]

    def characters_of(raw: dict[str, Any]) -> list[tuple[str, str]]:
        return [(label, url) for label, url, aliases in hubs if iph.matches_character(raw, aliases)]
    return characters_of


def _compare_hub_tops(records, mm_index, brand_index, age_tops, hub_keys, *, min_ivs: float,
                      age_max_per_brand: int) -> dict[str, set[str]]:
    """歯止めで比べる年齢 hub の上位 XMAS_HUB_COMPARE_N 件の ASIN。"""
    hub_tops = dict(age_tops)
    for hub_key in set(hub_keys) - set(hub_tops):
        # --age-hubs で年齢 hub を絞ったときも、比べる相手は本番と同じ選び方で作る
        hub_items = build_age_hub(records, mm_index, AGE_HUBS[hub_key],
                                  top_n=XMAS_HUB_COMPARE_N, min_ivs=min_ivs,
                                  brand_index=brand_index, max_per_brand=age_max_per_brand)
        hub_tops[hub_key] = {r.asin for r in hub_items}
    return hub_tops


def _write_xmas_pages(records, mm_index, brand_index, age_tops, out_hugo: Path, generated_at: str,
                      counts: dict[str, int], *, min_ivs: float, age_max_per_brand: int,
                      ranking_history, today, raw_index: dict[str, dict[str, Any]] | None = None,
                      price_watch_dir: Path | None = None, price_history_dir: Path | None = None,
                      raw_root: Path | None = None) -> dict[str, list]:
    """navi-brain#166 F10: クリスマスページ 7 本分の JSON と xmas_index.json を書く。
    戻り値は作ったページの商品 ({key: items}。誕生日ページの歯止めで比べる)。

    作らないページも items を空にして書く (Hugo 側は items が空なら noindex にして
    サイトマップから外す。partials/is_empty_feature.html)。xmas_index.json には作った
    ページだけを載せ、年齢 hub とクリスマスページどうしのリンクはこれだけを見る。
    """
    hub_tops = _compare_hub_tops(records, mm_index, brand_index, age_tops,
                                 {p["hub"] for p in XMAS_PAGES.values()},
                                 min_ivs=min_ivs, age_max_per_brand=age_max_per_brand)
    import xmas_page
    raw_index = raw_index or {}
    # navi-brain#214 第 2 弾: 贈った相手の性別 (声) と遊びのタイプは記事ごとに 1 回だけ数える
    genders = {asin: xmas_page.voice_genders(raw) for asin, raw in raw_index.items()}
    types = {}
    for asin, raw in raw_index.items():
        t = xmas_page.play_type_of(raw)
        types[asin] = t.key if t else None
    type_weights = load_xmas_type_weights()
    accepted, skipped = build_xmas_pages(records, mm_index, brand_index, hub_tops, min_ivs=min_ivs,
                                         genders=genders, types=types, type_weights=type_weights)
    voice_groups = xmas_voice_groups(records, mm_index, genders, types, min_ivs=min_ivs)
    characters_of = _xmas_characters_of()
    # 楽天・Yahoo のボタンの URL を、カードの価格 (overlay_current_prices) と同じ照合結果から選ぶ
    import market_prices
    matched = None
    if raw_root is not None:
        matched = {shop: market_prices.load_matched_index(raw_root / f"{shop}_matched.json")
                   for shop in ("rakuten", "yahoo")}
    dirs = {k: v for k, v in (("price_watch_dir", price_watch_dir),
                              ("price_history_dir", price_history_dir)) if v is not None}
    ordered: dict[str, list] = {}
    for key, page in XMAS_PAGES.items():
        if page["kind"] == "school":
            continue
        items = prioritize_ranked(accepted.get(key, []), ranking_history, today)
        if page["kind"] == "gender":
            items = demote_other_gender(items, genders, page["gender"])
        if page["kind"] == "grade" and page["core"][0] >= 120:
            # 高学年: 売れ筋の優先より「対象年齢の下限 10 歳〜を上に」を先にする (幼すぎる物を上に出さない)
            items = sorted(items, key=lambda r: (mm_index.get(r.asin) or 0) < page["core"][0])
        ordered[key] = items
    school, school_grades = _xmas_school_items(ordered)
    ordered["xmas-age-6"] = school
    if not school:
        skipped["xmas-age-6"] = "no_grade_pages"
    index = []
    hub_rows = []
    for key, page in XMAS_PAGES.items():
        items = ordered.get(key, [])
        payload = serialize_hub(items, key, generated_at)
        payload["label"] = page["label"]
        payload["kind"] = page["kind"]
        payload["age"] = page["age"]
        payload["age_label"] = page.get("age_label", page["label"])
        if page.get("gender"):
            payload["gender"] = page["gender"]
        payload["budget_max"] = page.get("budget", XMAS_BUDGET_MAX)
        extra = None
        if items and raw_index:
            # navi-brain#214 v2: 順位の理由・声・公式・ふだんの価格・FAQ (scripts/xmas_page.py)
            per, extra = xmas_page.build_page_extras(
                items, raw_index, page, mm_index, rank_days_threshold=RANK_DAYS_PRIORITY_THRESHOLD,
                generated_at=generated_at, characters_of=characters_of, matched=matched,
                genders=genders, voice_groups=voice_groups,
                gender_links=_xmas_gender_links(page, ordered), **dirs)
            for entry in payload["items"]:
                entry["xmas"] = per.get(entry["asin"])
            payload["xmas_page"] = extra
        if page["kind"] == "school" and items:
            payload["school_grades"] = school_grades
            for entry in payload["items"]:
                entry["grade"] = next((g["key"] for g in school_grades if entry["asin"] in g["asins"]), None)
        if key in skipped:
            payload["skipped"] = skipped[key]
        (out_hugo / f"{key}.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        counts[key] = len(items)
        if items:
            row = {"key": key, "label": page["label"], "hub": page["hub"], "url": f"/{key}/",
                   "kind": page["kind"], "age": page["age"]}
            if page.get("gender"):
                row["gender"] = page["gender"]
            index.append(row)
            hub_rows.append({**row, "count": len(items),
                             "types": [t["label"] for t in (extra or {}).get("type_counts", [])[:2]],
                             "median_price": (extra or {}).get("median_price")})
    (out_hugo / "xmas_index.json").write_text(
        json.dumps(index, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    # まとめ /xmas/ (#214 第 2 弾): 年齢 × 男女・学年の早見表と、声の多い遊びのタイプ。購入リンクは置かない
    (out_hugo / "xmas.json").write_text(json.dumps({
        "generated_at": generated_at, "pages": hub_rows,
        "voice_groups": xmas_page.voice_group_rows(voice_groups),
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {k: v for k, v in ordered.items() if v and k not in skipped}


def _write_birthday_pages(records, mm_index, brand_index, age_tops, out_hugo: Path, generated_at: str,
                          counts: dict[str, int], *, min_ivs: float, age_max_per_brand: int,
                          ranking_history, today, xmas_ordered: dict[str, list],
                          raw_index: dict[str, dict[str, Any]] | None = None,
                          price_watch_dir: Path | None = None, price_history_dir: Path | None = None,
                          raw_root: Path | None = None) -> None:
    """誕生日 × 年齢のページ (BDAY_PAGES) の JSON と birthday_index.json を書く。

    本文はクリスマスページと同じ部品 (partials/xmas_page.html・scripts/xmas_page.py) で、
    payload["occasion"] = "誕生日" で言葉を切り替える。作らないページも items を空にして書く
    (noindex・サイトマップから外す。partials/is_empty_feature.html)。
    """
    hub_tops = _compare_hub_tops(records, mm_index, brand_index, age_tops,
                                 {p["hub"] for p in BDAY_PAGES.values()},
                                 min_ivs=min_ivs, age_max_per_brand=age_max_per_brand)
    xmas_items = {k: {r.asin for r in v} for k, v in xmas_ordered.items()}
    accepted, skipped = build_birthday_pages(records, mm_index, brand_index, hub_tops, xmas_items,
                                             min_ivs=min_ivs)
    import xmas_page
    import market_prices
    raw_index = raw_index or {}
    matched = None
    if raw_root is not None:
        matched = {shop: market_prices.load_matched_index(raw_root / f"{shop}_matched.json")
                   for shop in ("rakuten", "yahoo")}
    dirs = {k: v for k, v in (("price_watch_dir", price_watch_dir),
                              ("price_history_dir", price_history_dir)) if v is not None}
    characters_of = _xmas_characters_of()
    index = []
    for key, page in BDAY_PAGES.items():
        items = prioritize_ranked(accepted.get(key, []), ranking_history, today)
        page = {**page, "occasion": BDAY_OCCASION}
        payload = serialize_hub(items, key, generated_at)
        payload.update({"label": page["label"], "kind": page["kind"], "age": page["age"],
                        "age_label": page["label"], "occasion": BDAY_OCCASION,
                        "budget_max": page.get("budget", XMAS_BUDGET_MAX),
                        "xmas_shared_max": BDAY_XMAS_SHARED_MAX})
        if xmas_items.get(page["xmas"]):
            payload["xmas_url"] = f"/{page['xmas']}/"
        if items and raw_index:
            per, extra = xmas_page.build_page_extras(
                items, raw_index, page, mm_index, rank_days_threshold=RANK_DAYS_PRIORITY_THRESHOLD,
                generated_at=generated_at, characters_of=characters_of, matched=matched, **dirs)
            for entry in payload["items"]:
                entry["xmas"] = per.get(entry["asin"])
            payload["xmas_page"] = extra
        if key in skipped:
            payload["skipped"] = skipped[key]
        (out_hugo / f"{key}.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        counts[key] = len(items)
        if items:
            index.append({"key": key, "label": page["label"], "hub": page["hub"], "url": f"/{key}/",
                          "age": page["age"]})
    (out_hugo / "birthday_index.json").write_text(
        json.dumps(index, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _xmas_gender_links(page: dict[str, Any], ordered: dict[str, list]) -> list[dict[str, str]]:
    """男女共通のページから同じ年齢の男の子・女の子のページへ、男女のページから男女共通のページへ (できたものだけ)。"""
    if page["kind"] == "gender":
        key = f"xmas-age-{page['age']}"
        return ([{"label": f"{page['age_label']}のクリスマスプレゼント（男女共通）", "url": f"/{key}/"}]
                if ordered.get(key) else [])
    if page["kind"] != "age":
        return []
    out = []
    for key, p in XMAS_PAGES.items():
        if p["kind"] == "gender" and p["age"] == page["age"] and ordered.get(key):
            out.append({"label": f"{p['label']}へのクリスマスプレゼント", "url": f"/{key}/",
                        "gender": p["gender"]})
    return out


def _xmas_school_items(ordered: dict[str, list]):
    """小学生のまとめ (xmas-age-6) の商品: 作った学年ページの上位 XMAS_SCHOOL_PER_GRADE 件ずつ。

    15 件のランキングをやめ、学年の早見表＋各学年の代表にする (#214 3 章: 候補の半分が 6 歳〜に集まり、
    低学年のページと重なるため)。同じ商品が 2 つの学年に入るときは先の学年に残し、後の学年は次の商品を出す。
    学年ページが 1 本もできなかった日は空 (作らない)。学年ページの歯止めを通っていない商品を並べないため。
    戻り値は (商品, [{key, label, url, asins, count}])。
    """
    grades = [(k, p) for k, p in XMAS_PAGES.items() if p["kind"] == "grade" and ordered.get(k)]
    picked: list = []
    used: set[str] = set()
    rows = []
    for key, page in grades:
        mine = [r for r in ordered[key] if r.asin not in used][:XMAS_SCHOOL_PER_GRADE]
        used.update(r.asin for r in mine)
        picked.extend(mine)
        rows.append({"key": key, "label": page["label"], "url": f"/{key}/",
                     "asins": [r.asin for r in mine], "count": len(ordered[key])})
    return picked, rows


def _write_family_games(records, mm_index, brand_index, out_hugo: Path, generated_at: str,
                        counts: dict[str, int], *, min_ivs: float, ranking_history, today,
                        raw_index: dict[str, dict[str, Any]],
                        price_watch_dir: Path | None = None, price_history_dir: Path | None = None,
                        raw_root: Path | None = None, per_asin_dir: Path | None = None) -> None:
    """navi-brain#216 案 A: 家族で遊べるゲーム (年齢別) /family-games/ の JSON を書く (scripts/family_games_page.py)。"""
    import family_games_page as fg
    import market_prices
    import product_image
    extras: dict[str, Any] = {k: v for k, v in (("price_watch_dir", price_watch_dir),
                                                ("price_history_dir", price_history_dir)) if v is not None}
    if raw_root is not None:
        extras["matched"] = {shop: market_prices.load_matched_index(raw_root / f"{shop}_matched.json")
                             for shop in ("rakuten", "yahoo")}
    payload = fg.build_payload(
        records, raw_index, mm_index, brand_index, min_ivs=min_ivs, generated_at=generated_at,
        rank_days_threshold=RANK_DAYS_PRIORITY_THRESHOLD,
        prioritize=lambda items: prioritize_ranked(items, ranking_history, today),
        serialize=_record_to_payload_common, extras_kwargs=extras,
        amazon_item_of=lambda asin: product_image.load_amazon_item(per_asin_dir, asin))
    (out_hugo / f"{fg.PAGE_KEY}.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    counts[fg.PAGE_KEY] = payload["count"]
    for band in payload["games_page"]["bands"]:
        if band.get("skipped"):
            logger.warning("%s %s: not built (%s)", fg.PAGE_KEY, band["label"], band["skipped"])
        else:
            logger.info("%s %s: %d items", fg.PAGE_KEY, band["label"], band["count"])


def _write_kind_page(ip, section: str, records, mm_index, out_hugo: Path, generated_at: str,
                     counts: dict[str, int], *, ranking_history, today, raw_index: dict[str, dict[str, Any]],
                     price_watch_dir: Path | None = None, price_history_dir: Path | None = None,
                     raw_root: Path | None = None, per_asin_dir: Path | None = None) -> None:
    """navi-brain#218: /indoor-play/・/magnet-blocks/ の JSON を書く (ip = そのページの module)。"""
    import market_prices
    import product_image
    extras: dict[str, Any] = {k: v for k, v in (("price_watch_dir", price_watch_dir),
                                                ("price_history_dir", price_history_dir)) if v is not None}
    if raw_root is not None:
        extras["matched"] = {shop: market_prices.load_matched_index(raw_root / f"{shop}_matched.json")
                             for shop in ("rakuten", "yahoo")}
    payload = ip.build_payload(
        records, raw_index, mm_index, generated_at=generated_at,
        rank_days_threshold=RANK_DAYS_PRIORITY_THRESHOLD,
        prioritize=lambda items: prioritize_ranked(items, ranking_history, today),
        serialize=_record_to_payload_common, extras_kwargs=extras,
        amazon_item_of=lambda asin: product_image.load_amazon_item(per_asin_dir, asin))
    (out_hugo / f"{ip.PAGE_KEY}.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    counts[ip.PAGE_KEY] = payload["count"]
    if payload.get("skipped"):
        logger.warning("%s: not built (%s)", ip.PAGE_KEY, payload["skipped"])
    else:
        logger.info("%s: %d items (%s)", ip.PAGE_KEY, payload["count"],
                    ", ".join(f"{k['key']}={k['count']}" for k in payload[section]["kinds"]))


def write_xmas_type_weights(articles_dir: Path, out_path: Path = XMAS_TYPE_WEIGHTS_PATH, *,
                            min_ivs: float = 3.8, per_asin_dir: Path | None = None,
                            raw_root: Path | None = None, today: date | None = None) -> dict[str, Any]:
    """男の子・女の子のページのタイプの比率 (data/xmas_type_weights.json) を作り直す (月に 1 回)。

    ページを作るときと同じ価格 (日次観測で上書き) と同じ候補の条件で数える。
    """
    import ip_hubs as iph
    import xmas_page
    records = _dedupe_by_asin(load_articles(articles_dir))
    overlay_current_prices(records, per_asin_dir, raw_root=raw_root)
    mm_index = build_min_months_index(articles_dir)
    raw_index = iph.load_raw_articles(articles_dir)
    genders = {asin: xmas_page.voice_genders(raw) for asin, raw in raw_index.items()}
    types = {}
    for asin, raw in raw_index.items():
        t = xmas_page.play_type_of(raw)
        types[asin] = t.key if t else None
    groups = xmas_voice_groups(records, mm_index, genders, types, min_ivs=min_ivs)
    payload = {
        "_doc": ("navi-brain#214 第 2 弾: 3〜5 歳の男の子・女の子のページで、その性別に贈った声がある候補の"
                 "遊びのタイプの件数と比率 (いちばん多いタイプ = 1.0)。順位が毎日入れ替わらないよう月に 1 回だけ作り直す: "
                 "python scripts/build_category_hubs.py --write-xmas-type-weights"),
        "generated": (today or date.today()).isoformat(),
        "min_voiced": XMAS_TYPE_MIN_VOICED,
        "groups": groups,
    }
    Path(out_path).write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--articles-dir", default="data/articles", type=Path)
    parser.add_argument("--out-hugo", default="hugo/data/features", type=Path)
    parser.add_argument("--top-n", type=int, default=24)
    parser.add_argument("--min-ivs", type=float, default=3.8)
    parser.add_argument("--themes", nargs="*", default=list(THEMES.keys()),
                        choices=list(THEMES.keys()))
    parser.add_argument("--age-hubs", nargs="*", default=list(AGE_HUBS.keys()),
                        choices=list(AGE_HUBS.keys()),
                        help="生成する年齢 hub キー (既定=全件)。")
    parser.add_argument("--age-max-per-brand", type=int, default=AGE_MAX_PER_BRAND,
                        help="年齢 hub の上位に載せる同一メーカーの上限件数 (0 で上限なし)。")
    # #4007: 価格を日次観測で上書きするための per_asin スナップショット置き場。
    parser.add_argument("--per-asin-dir", default=Path("data/raw/per_asin"), type=Path)
    # #4007 follow-up 1: data/raw/{rakuten,yahoo}_matched.json の親ディレクトリ。
    # 楽天/Yahoo 価格を build_post.py と同じ matched JSON で更新するために使う。
    parser.add_argument("--raw-root", default=Path("data/raw"), type=Path)
    # navi-brain#211: キャラクター別の束ねページ (scripts/ip_hubs.py の IP_HUBS)
    from ip_hubs import IP_HUBS
    parser.add_argument("--ip-hubs", nargs="*", default=list(IP_HUBS.keys()),
                        choices=list(IP_HUBS.keys()))
    parser.add_argument("--log-level", default="INFO")
    parser.add_argument("--write-xmas-type-weights", action="store_true",
                        help="男の子・女の子のクリスマスページのタイプの比率を作り直して終わる (月に 1 回)。")
    args = parser.parse_args(argv)
    logging.basicConfig(level=args.log_level,
                        format="%(levelname)s %(name)s: %(message)s")
    if args.write_xmas_type_weights:
        payload = write_xmas_type_weights(args.articles_dir, min_ivs=args.min_ivs,
                                          per_asin_dir=args.per_asin_dir, raw_root=args.raw_root)
        print(json.dumps({k: g["voiced"] for k, g in payload["groups"].items()}, ensure_ascii=False))
        return 0
    counts = run(args.articles_dir, args.out_hugo,
                 top_n=args.top_n, min_ivs=args.min_ivs,
                 themes=args.themes, age_hubs=args.age_hubs,
                 per_asin_dir=args.per_asin_dir,
                 raw_root=args.raw_root,
                 age_max_per_brand=args.age_max_per_brand,
                 ip_hubs=args.ip_hubs)
    print(json.dumps(counts, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
