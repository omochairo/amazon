#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""記事生成の候補選定 (03-invoke-jules.yml の pick-asin の Python 版, #9073)。

K8 の記事レーン (``writer_lane.py``) が使う。03 の inline Python
(``.github/workflows/03-invoke-jules.yml`` の pick-asin step) と同じ規則で候補を並べ、
各 ASIN の出自 (#4964 の台帳用) を付けて返す:

  first_party_pool (omcha-ops#264, 1 run 最大 FIRST_PARTY_PICKS_PER_RUN 件)
  → ranking_pool (#810, shuffle)
  → rewrite_queue (#5490, 最大 REWRITE_PICKS_PER_RUN 件)
  → keyword 候補 (shuffle)

並べる前に、**全プールの候補**からジャンル不一致 (#2823) と blocklist 済みを外す
(#9155)。取得時のゲートは入口ごとに付けてきたが、新しい入口を足すたびに付け忘れた
(2026-07-16〜19 の ranking-sniper、09 月の first-party)。記事生成に渡す直前の
ここを唯一の関門にして、入口側のゲートは「早めに落とす」最適化として扱う。
判定不能 (snapshot 無し・root 無し) は従来どおり通す (fail-open)。
手動指定 (03 の workflow_dispatch asin) はここを通らない。

その後 ``score_per_asin_info.should_defer`` で素材ゼロ品と、非販売ソースが 2 件
揃っていない品を外す (#1600 / #9025 / #9199)。first-party も同じ基準で待たせるが、
上限で切る**前に**外す (待っている ASIN に枠を占有させない)。first-party は落とさず
待たせるだけで、34-third-party-sources が優先して集める。安全弁 (全候補 defer なら
defer を無効化) は first-party を数えずに判定し、first-party の待ちは解除しない。

03 の pick-asin はこのモジュールを呼ぶだけにした (#9155)。03 と GitLab 側で
規則が 2 重に書かれていた頃の名残で、``scripts/tests/test_article_pick.py`` は
03 の inline コードと repoless を同じ入力で実行して比べている。
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import random
import re
import sys

import candidate_priority
from source_rules import is_new_product

ASIN_RE = re.compile(r"^B0[A-Z0-9]{8}$")


def _warn(msg: str) -> None:
    if os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::warning::{msg}")
    else:
        print(f"warning: {msg}", file=sys.stderr)


def _valid_asins(values) -> list:
    return [a for a in values if isinstance(a, str) and ASIN_RE.match(a)]


def load_ranking_pool(path: str = "data/raw/ranking_pool.json") -> list:
    try:
        with open(path, encoding="utf-8") as f:
            return _valid_asins(json.load(f).get("asins", []))
    except FileNotFoundError:
        return []


def load_first_party_pool(path: str = "data/raw/first_party_pool.json") -> list:
    """無い/壊れていれば空 (収集レーンが無い間はこれが常態)。"""
    try:
        with open(path, encoding="utf-8") as f:
            return _valid_asins(json.load(f).get("asins", []))
    except FileNotFoundError:
        return []
    except (json.JSONDecodeError, TypeError, ValueError, AttributeError) as e:
        _warn(f"first_party_pool skipped: {e}")
        return []


def load_blocklist(path: str = "data/asin_blocklist.json") -> set:
    """``{"blocked": [{"asin": ...}]}`` の ASIN 集合 (fetch_amazon._load_asin_blocklist と同じ形式)。

    無い/壊れていれば空 (pick を止めない)。
    """
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return set()
    except (OSError, ValueError) as e:  # ValueError: JSONDecodeError / UnicodeDecodeError
        _warn(f"asin blocklist skipped: {e}")
        return set()
    blocked = data.get("blocked") if isinstance(data, dict) else None
    if not isinstance(blocked, list):  # {"blocked": null} などで pick を止めない
        return set()
    return {e["asin"] for e in blocked
            if isinstance(e, dict) and isinstance(e.get("asin"), str)}


def load_quarantine(path: str = "data/asin_quarantine.json") -> set:
    """``{"candidates": [{"asin": ...}]}`` の ASIN 集合 (#11311)。

    リセラー高値の疑いで退避され、人のレビュー待ちの ASIN (#2186)。恒久ブロックでは
    ないが、レビュー前に pick し直しても同じ判定で退避されるだけなので、
    candidates に載っている間は pick しない (取り除けば次の run で候補に戻る)。
    無い/壊れていれば空 (pick を止めない)。
    """
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return set()
    except (OSError, ValueError) as e:
        _warn(f"asin quarantine skipped: {e}")
        return set()
    rows = data.get("candidates") if isinstance(data, dict) else None
    if not isinstance(rows, list):  # {"candidates": null} などで pick を止めない
        return set()
    return {e["asin"] for e in rows
            if isinstance(e, dict) and isinstance(e.get("asin"), str)}


def _exclusion_filter(blocked, genre_flagged):
    """ASIN -> 外す理由 ("blocklist" / "genre") か None を返す関数を作る。

    判定は 1 ASIN 1 回だけ (ジャンル判定は per_asin の snapshot を読むので)。
    """
    cache = {}

    def reason(a):
        if a not in cache:
            r = None
            if a in blocked:
                r = "blocklist"
            elif genre_flagged is not None:
                try:
                    if genre_flagged(a):
                        r = "genre"
                except Exception:  # 判定の失敗で pick を止めない (fail-open)
                    r = None
            cache[a] = r
        return cache[a]

    return reason, cache


# 直近の select_candidates で候補から外した商品と理由 (navi-brain#301)。[{"asin", "pool", "reason"}]
# reason: genre / blocklist / same_product / deferred (出典の収集待ち)。記事レーンが台帳に残す
LAST_DROPS: list = []


def _record_drops(feed, pool_of, excluded_seen, same_hits, deferred) -> None:
    LAST_DROPS.clear()
    waiting = set(deferred)
    for a in dict.fromkeys(feed):
        reason = excluded_seen.get(a) or ("same_product" if same_hits.get(a) else None) or (
            "deferred" if a in waiting else None)
        if reason:
            LAST_DROPS.append({"asin": a, "pool": pool_of(a), "reason": reason})


def select_candidates(items, existing, ranking_pool, first_party_all,
                      rewrite_candidates, seed, scorer=None,
                      first_party_cap: int = 2, rewrite_cap: int = 2,
                      has_amazon_item=None, genre_flagged=None, blocked=None,
                      recent_character_counts=None, character_terms_path=None,
                      existing_class_counts=None, has_browse_nodes=True,
                      cluster_cap: int = 3, cluster_plan_path=None, now=None,
                      same_product=None) -> list:
    """候補を優先順に並べ、``{"asin", "pool", "source_keyword"}`` のリストで返す。

    cluster_cap: まとめの予定表 (data/cluster_plan.yaml) に当たる商品を、keyword 枠の先頭に
    置く上限 (navi-brain#218 C3)。超えた分は捨てずに後ろへ回す。cluster_plan_path / now はテスト用。

    items: amazon.json の items[]。existing: 除外する ASIN (既存記事・open PR/MR・lock)。
    rewrite_candidates: ``rewrite_queue.pending_rewrite_candidates`` の戻り値
    (取得に失敗したら None)。scorer: ``score_per_asin_info`` (None なら defer しない)。
    has_amazon_item: ASIN -> per_asin に商品データがあるか (None なら判定しない)。
    genre_flagged: ASIN -> ジャンル不一致か (None なら判定しない)。
    blocked: blocklist 済み ASIN の集合 (None なら判定しない)。
    genre_flagged / blocked は全プールに効く (#9155)。
    same_product: ASIN -> 同じ商品の既存記事の ASIN か None (navi-brain#211 R0。
    ``same_product_guard.make_checker``)。新しく書く候補 (first-party・ランキング・keyword) に効く。
    書き直しの候補は既存記事そのものなので掛けない。None なら判定しない。
    pool が空文字の行は出自不明 (台帳に書かない)。
    """
    excluded_reason, excluded_seen = _exclusion_filter(blocked or set(), genre_flagged)
    candidates = [i["asin"] for i in items
                  if isinstance(i, dict) and isinstance(i.get("asin"), str)
                  and ASIN_RE.match(i["asin"])]
    same_hits: dict = {}
    claim = getattr(same_product, "claim", None)

    def not_same_product(a, take=True):
        """既存記事 (と、この回で先に残した候補) と同じ商品なら False。残すものは claim する。

        take=False は見るだけ。まだ待たせるかもしれない候補に claim すると、待ちの ASIN が
        同じ商品の別の ASIN を締め出す。"""
        if same_product is None:
            return True
        if a not in same_hits:
            try:
                hit = same_product(a)
                if hit is None and not take:
                    return True
                same_hits[a] = hit
                if hit is None and claim is not None:
                    claim(a)
            except Exception:  # 判定の失敗で pick を止めない (fail-open)
                same_hits[a] = None
        return same_hits[a] is None

    fp_remaining = [a for a in dict.fromkeys(first_party_all) if a not in existing]
    # #9155: ジャンル不一致・blocklist 済みは上限で切る**前に**外す (枠を占有させない)。
    # 「データ待ち」より先に外す: blocklist 済みは商品データも消してあるので、後で
    # 外すと取得されることのない ASIN が「待ち」として毎回ログに出続ける。
    fp_remaining = [a for a in fp_remaining
                    if excluded_reason(a) is None and not_same_product(a, take=False)]
    # #9155: 商品データの無い first-party は取得されるまで待たせる (03 と同じ)。
    # 上限で切る前に外す: 後で外すとデータの無い ASIN が枠を占有し続ける。
    if has_amazon_item is not None:
        fp_waiting = [a for a in fp_remaining if not has_amazon_item(a)]
        if fp_waiting:
            print(f"first-party waiting for amazon data (#9155): {len(fp_waiting)} "
                  f"{fp_waiting[:10]}")
        fp_remaining = [a for a in fp_remaining if a not in set(fp_waiting)]
    # #9199: 非販売ソースが 2 件揃うまで待たせる (sources_v5 で確実に落ちるため)。
    # 落とさない: 34-third-party-sources が first-party を先頭で集める。
    if scorer is not None:
        try:
            fp_scores = {a: scorer.score_asin(a) for a in fp_remaining}
            fp_src_waiting = [a for a in fp_remaining if scorer.should_defer(fp_scores[a])]
            if fp_src_waiting:
                print(f"first-party waiting for third-party sources (#9199): "
                      f"{len(fp_src_waiting)} {fp_src_waiting[:10]}")
                exhausted = getattr(scorer, "sources_exhausted", None)
                stuck = [a for a in fp_src_waiting
                         if exhausted is not None and exhausted(fp_scores[a])]
                if stuck:
                    # 収集を試しても揃わなかった。待ち続けて記事にならないので人が見る。
                    _warn(f"first-party sources exhausted (#9199): {len(stuck)} "
                          f"{stuck[:10]} — 収集済みでも非販売ソース 2 件に届かない")
                fp_remaining = [a for a in fp_remaining if a not in set(fp_src_waiting)]
        except Exception as e:  # スコア計算失敗は pick を止めない (従来どおり通す)
            _warn(f"first-party source check skipped: {e}")
    # 残った候補どうしの同じ商品は、待ちを外したここで 1 本にする
    fp_remaining = [a for a in fp_remaining if not_same_product(a)]
    first_party_pool = fp_remaining[:max(first_party_cap, 0)]
    if first_party_pool:
        print(f"first-party-ready (omcha-ops#264): {len(fp_remaining)} remaining "
              f"(pool {len(first_party_all)}) -> picking {len(first_party_pool)} {first_party_pool}")
    first_party_set = set(first_party_pool)
    ranking_set = set(ranking_pool)
    remaining_ranking = [a for a in dict.fromkeys(ranking_pool)
                         if a not in existing and a not in first_party_set
                         and excluded_reason(a) is None and not_same_product(a)]
    remaining_kw = [a for a in candidates
                    if a not in existing and a not in ranking_set and a not in first_party_set
                    and excluded_reason(a) is None and not_same_product(a)]
    same_excluded = sorted((a, b) for a, b in same_hits.items() if b)
    if same_excluded:
        print(f"excluded at pick, same product as an existing article (navi-brain#211 R0): "
              f"{len(same_excluded)} {same_excluded[:10]}")

    rewrite_first = []
    if rewrite_candidates is not None:
        pool = [a for a in rewrite_candidates if a not in existing and a not in ranking_set
                and excluded_reason(a) is None]
        # navi-brain#117: 待ちの書き直しは上限で切る**前に**外す (first-party と同じ)。
        # 後で外すと、先頭の待ちの ASIN が枠を占有して書き直しが回らなくなる
        if scorer is not None:
            try:
                waiting = [a for a in pool if scorer.should_defer(scorer.score_asin(a))]
                if waiting:
                    print(f"rewrite waiting for sources (navi-brain#117): {len(waiting)} "
                          f"{waiting[:10]}")
                pool = [a for a in pool if a not in set(waiting)]
            except Exception as e:  # スコア計算失敗は pick を止めない (従来どおり通す)
                _warn(f"rewrite source check skipped: {e}")
        rewrite_first = pool[:max(rewrite_cap, 0)]
        if pool:
            print(f"rewrite-ready (#5490): {len(pool)} -> picking {len(rewrite_first)} "
                  f"{rewrite_first}")

    for why in ("genre", "blocklist"):
        hit = sorted(a for a, r in excluded_seen.items() if r == why)
        if hit:
            print(f"excluded at pick, {why} (#9155): {len(hit)} {hit[:10]}")

    rng = random.Random(seed)
    rng.shuffle(remaining_ranking)
    rng.shuffle(remaining_kw)
    # navi-brain#301: ランキングの中は新しい商品が先 (同じ組の中は上の無作為の順のまま)。検索のクリックは
    # 新しい商品に集まり、古い商品は売れ筋から選んでも無作為に選んだ商品と変わらない
    # その中は 5,000 円以上で格付けのあるメーカーの品が先 (K 2027-01-02)。並びだけで、外しはしない
    remaining_ranking.sort(key=lambda a: (not is_new_product(a), not candidate_priority.price_first(a)))
    # keyword 枠のみ優先スコア順。同点は上の seed shuffle 順を保つ。
    remaining_kw = list(dict.fromkeys(remaining_kw))  # 同じ ASIN が重複していても 1 件に
    _zero = (0, {"asin_prefix": 0, "character": 0, "origin_demand": 0,
                 "brand_tier": 0, "price": 0, "similarity": 0, "cluster": 0}, None)
    priority = {}
    # navi-brain#218 C3: まとめの予定表に当たる商品を先に選ぶ (点は candidate_priority の cluster)
    # 予定表の期間は日本の日付。記事レーンは 02:30 に動くので、UTC のままだと前日になる
    today = (now or _dt.datetime.now(_dt.timezone.utc)).astimezone(
        _dt.timezone(_dt.timedelta(hours=9))).date()
    try:
        import cluster_plan
        plan = cluster_plan.load(cluster_plan_path or cluster_plan.DEFAULT_PATH)
    except Exception as e:  # 予定表が読めなくても pick を止めない
        _warn(f"cluster plan skipped: {e}")
        plan = []
    cluster_of = {}
    try:
        terms = candidate_priority.load_character_terms(
            character_terms_path or candidate_priority.DEFAULT_CHARACTER_PATH)
        terms_file_exists = os.path.isfile(character_terms_path or candidate_priority.DEFAULT_CHARACTER_PATH)
        class_counts = existing_class_counts or {}
        by_asin = {i.get("asin"): i for i in items if isinstance(i, dict)}
        for a in remaining_kw:
            priority[a] = (candidate_priority.score_candidate(
                by_asin.get(a) or {}, existing_class_counts=class_counts, character_terms=terms,
                has_browse_nodes=has_browse_nodes, clusters=plan, today=today)
                if terms_file_exists else _zero)
            # 点を付けないとき (辞書が無い) は上限も掛けない (先頭に来ないのに後ろへ回すことになる)
            if plan and terms_file_exists:
                hit = cluster_plan.match_item(by_asin.get(a) or {}, plan, today)
                if hit is not None:
                    cluster_of[a] = hit.key
    except Exception as e:  # 点数の計算の失敗で pick を止めない (今までどおりの無作為の順に戻す)
        _warn(f"candidate priority skipped, keeping seeded order: {e}")
        priority = {a: _zero for a in remaining_kw}
        cluster_of = {}
    remaining_kw.sort(key=lambda a: -priority[a][0])
    # supply-random の類似品は最大1件、同一キャラクターは最大1件に制限。
    # 直近7日の既選出が3件以上あるキャラクターも今回の候補から除外する。
    try:
        recent = (recent_character_counts if recent_character_counts is not None
                  else candidate_priority.load_recent_character_counts())
    except Exception as e:  # 記録が読めなくても pick を止めない (直近 7 日の上限だけ掛けない)
        _warn(f"recent character counts skipped: {e}")
        recent = {}
    selected_chars, similar_kept, capped, cap_examples = set(), False, [], []
    similar_excluded, character_excluded, cluster_excluded = [], [], []
    cluster_kept = 0
    for a in remaining_kw:
        score, breakdown, char = priority[a]
        # まとめの商品が 1 回の本数を全部取らないように、上限を超えた分は後ろへ回す
        if a in cluster_of and cluster_kept >= max(cluster_cap, 0):
            cluster_excluded.append(a)
            continue
        if char and recent.get(char, 0) >= 3:
            character_excluded.append(a)
            continue
        if char and char in selected_chars:
            character_excluded.append(a)
            continue
        if breakdown["similarity"] and similar_kept:
            similar_excluded.append(a)
            continue
        capped.append(a)
        if a in cluster_of:
            cluster_kept += 1
        if char:
            selected_chars.add(char)
        if breakdown["similarity"]:
            similar_kept = True
    # 上限に掛かった候補は捨てずに後ろへ回す (点数順のまま)。出典待ちの defer で
    # 前の候補が減ったときに、1 日の本数が落ちないようにするため。
    demoted = [a for a in remaining_kw
               if a in set(similar_excluded) | set(character_excluded) | set(cluster_excluded)]
    remaining_kw = capped + demoted
    if cluster_of:
        print(f"cluster candidates (navi-brain#218): {len(cluster_of)} "
              f"kept={cluster_kept} demoted={len(cluster_excluded)} "
              f"{sorted(set(cluster_of.values()))}")
    if similar_excluded or character_excluded:
        print(f"priority caps demoted: total={len(similar_excluded) + len(character_excluded)} "
              f"similar={len(similar_excluded)} e.g. {similar_excluded[:5]} "
              f"character={len(character_excluded)} e.g. {character_excluded[:5]}")
    remaining = first_party_pool + remaining_ranking + rewrite_first + [
        a for a in remaining_kw if a not in rewrite_first
    ]

    dropped_waiting = []
    if scorer is not None:
        try:
            kept, deferred, kept_other = [], [], []
            for a in remaining:
                if a in first_party_set:
                    kept.append(a)
                    continue
                if scorer.should_defer(scorer.score_asin(a)):
                    deferred.append(a)
                else:
                    kept.append(a)
                    kept_other.append(a)
            if deferred:
                print(f"info-zero/awaiting-sources deferred (#1600/#9199): {len(deferred)} "
                      f"e.g. {deferred[:10]}")
            if kept_other:
                remaining = kept
                dropped_waiting = deferred
            elif deferred:
                _warn("all candidates deferred (zero/unfetched); "
                      "proceeding without defer to avoid pool starvation")
        except Exception as e:  # スコア計算失敗は pick を止めない (best-effort)
            _warn(f"info scoring skipped, no defer applied: {e}")

    print(f"candidates={len(candidates)} ranking_pool={len(ranking_pool)} "
          f"first_party_pool={len(first_party_pool)} "
          f"existing_excluded={len(existing)} ranking_first={len(remaining_ranking)} "
          f"remaining={len(remaining)}")

    rewrite_set = set(rewrite_first)
    asin_meta = {i["asin"]: i for i in items
                 if isinstance(i, dict) and isinstance(i.get("asin"), str)}

    def origin_for(a):
        # まとめの予定表に当たった商品だけ cluster (予定の key) を足す (navi-brain#218)
        cl = {"cluster": cluster_of[a]} if a in cluster_of else {}
        empty_priority = {"priority_score": None, "priority_breakdown": None,
                          "character": None, **cl}
        if a in first_party_set:
            return {"asin": a, "pool": "first-party", "source_keyword": None, **empty_priority}
        if a in ranking_set:
            return {"asin": a, "pool": "ranking-sniper", "source_keyword": None, **empty_priority}
        if a in rewrite_set:
            return {"asin": a, "pool": "rewrite-queue", "source_keyword": None, **empty_priority}
        meta = asin_meta.get(a) or {}
        lane = meta.get("lane")
        if lane in ("demand", "supply-random", "cluster"):
            score, breakdown, character = priority.get(a, (0, {}, None))
            return {"asin": a, "pool": lane, "source_keyword": meta.get("source_keyword"),
                    "priority_score": score, "priority_breakdown": breakdown,
                    "character": character, **cl}
        return {"asin": a, "pool": "", "source_keyword": None, **empty_priority}

    def feed_pool(a):
        if a in ranking_set:
            return "ranking-sniper"
        return (asin_meta.get(a) or {}).get("lane") or ""

    _record_drops([a for a in ranking_pool + candidates if a not in existing and a not in rewrite_set],
                  feed_pool, excluded_seen, same_hits, dropped_waiting)
    return [origin_for(a) for a in remaining]


# #9239: マージされずに close された記事 PR の ASIN を、しばらく pick に戻さない。
# close すると ASIN は候補に戻り、同じ素材のまま次の pick で再生成されていた
# (B0FYCTJF5Z は #9098 → #9165 → #9225 と 3 日で 3 回、同じ sources_v5 で close)。
# close 理由は問わない: マージされなかった PR を同じ入力で作り直しても同じ結果になる。
FAILED_PR_COOLDOWN_DAYS = 14
# 窓の中でこの回数以上 close された ASIN は、素材を取り直すまで戻さず人に回す。
FAILED_PR_REPEAT_WINDOW_DAYS = 30
FAILED_PR_REPEAT_LIMIT = 2
# 記事を作る PR ではないもの (書き直しの予約・データの更新など)。題に ASIN が並ぶので、閉じると
# 記事が落ちたのと取り違える (#14098: 重複した書き直しの予約を 1 本閉じ、11 商品が 14 日止まった)
NON_ARTICLE_TITLE_RE = re.compile(
    r"^\s*(?:chore|data|fix|docs|test|refactor|ci|perf|revert|deps|build|style)(?:\([^)]*\))?!?:", re.I)


def _parse_ts(value):
    try:
        ts = _dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return ts if ts.tzinfo else ts.replace(tzinfo=_dt.timezone.utc)


def recently_failed(closed_prs, now, material_updated=None):
    """マージされずに close された記事 PR から、pick に戻さない ASIN を返す (#9239)。

    closed_prs: ``gh pr list --state closed --search is:unmerged --json title,closedAt``
    の行。ASIN はタイトルから拾う (03 が open PR を除外するのと同じ)。記事を作る PR でない題
    (NON_ARTICLE_TITLE_RE) は数えない。
    material_updated: ASIN -> 事前収集を最後に取り直した時刻 (無ければ None)。
    最後の close より後に取り直していれば、入力が変わったので回数に関わらず戻す
    (B0C6THPT89 は 2 回とも素材の収集前に close され、その後の収集で揃った)。

    戻り値: (cooling, stuck)。cooling は最後の close から FAILED_PR_COOLDOWN_DAYS 日
    待たせる ASIN、stuck は窓の中で FAILED_PR_REPEAT_LIMIT 回以上 close され、その後も
    素材が変わっていない ASIN (待っても同じ結果になる見込みが高いので、人が判断する)。
    """
    window = now - _dt.timedelta(days=FAILED_PR_REPEAT_WINDOW_DAYS)
    closes: dict = {}
    for pr in closed_prs or []:
        if not isinstance(pr, dict):
            continue
        ts = _parse_ts(pr.get("closedAt"))
        if ts is None or ts < window or NON_ARTICLE_TITLE_RE.match(str(pr.get("title") or "")):
            continue
        for a in set(re.findall(r"B0[A-Z0-9]{8}", str(pr.get("title") or "").upper())):
            closes.setdefault(a, []).append(ts)
    cooling, stuck = set(), set()
    for a, times in closes.items():
        last = max(times)
        updated = material_updated(a) if material_updated else None
        if updated is not None and updated > last:
            continue  # close の後に素材を取り直した: 入力が変わったので試し直す
        if len(times) >= FAILED_PR_REPEAT_LIMIT:
            stuck.add(a)
        elif now - last < _dt.timedelta(days=FAILED_PR_COOLDOWN_DAYS):
            cooling.add(a)
    return cooling, stuck


def _third_party_fetched_at(asin):
    try:
        with open(f"data/raw/per_asin/{asin}/third_party_sources.json", encoding="utf-8") as f:
            return _parse_ts(json.load(f).get("fetched_at"))
    except (OSError, ValueError, AttributeError):
        return None


def exclude_recently_failed(existing, path=None, now=None) -> set:
    """close 直後の ASIN を除外に足した集合を返す (#9239)。

    path は 03 が ``gh pr list`` で書く JSON (既定は環境変数 CLOSED_ARTICLE_PRS)。
    指定が無い・読めない入口 (GitLab 側など) は従来どおり除外しない (fail-open)。
    """
    path = path if path is not None else os.environ.get("CLOSED_ARTICLE_PRS", "")
    if not path:
        return set(existing)
    try:
        with open(path, encoding="utf-8") as f:
            rows = json.load(f)
    except (OSError, ValueError) as e:
        _warn(f"closed article PR cooldown skipped (#9239): {e}")
        return set(existing)
    cooling, stuck = recently_failed(rows, now or _dt.datetime.now(_dt.timezone.utc),
                                     _third_party_fetched_at)
    cooling -= set(existing)
    stuck -= set(existing)
    if cooling:
        print(f"cooldown after unmerged close (#9239): {len(cooling)} {sorted(cooling)[:10]}")
    if stuck:
        _warn(f"repeatedly closed without merge (#9239): {len(stuck)} {sorted(stuck)[:10]} "
              f"— {FAILED_PR_REPEAT_WINDOW_DAYS} 日で {FAILED_PR_REPEAT_LIMIT} 回以上 close。"
              f"pick から外している。素材を足すか blocklist に入れるかは人が判断する")
    return set(existing) | cooling | stuck


# #9410: Jules のセッションが FAILED で終わると PR が出ず、lock は 1 時間で外れるので、
# 同じ ASIN が次の run でまた選ばれる。FAILED は ASIN に固有で (B00JP15EE2 は 3 回作って
# 3 回とも、作成から数分で FAILED)、失敗理由は API からは分からない。
# 数えるのは FAILED だけ。COMPLETED で PR が出ない空振りは時間帯に固有で、作り直せば
# 通る (空振りした 5 ASIN は全部、後の run で記事になった) ので対象にしない。
# 記録は持たず、quota gate が読んだ session 一覧だけで判定する。ゲートは 24h の境界を
# 含むページまでしか読まないので、見えるのは「24h 以上・1 ページ (50 件) ぶん」
# (2026-10-12 の実測で 50 件 = 約 72h)。作成数が増えて見える範囲が縮めば、そのぶん
# 外れにくくなるだけ (LIST は 1 リクエスト約 1 分掛かるので、このために読み足さない)。
# 除外している間は session が作られないので、古い FAILED が窓から出るたびに 1 回ずつ
# 試し直しになる (3 回 / 窓)。止め切らないのは意図的: B00IUD8SFI は FAILED 4 回のあと
# 5 回目で PR が出た。
FAILED_SESSION_WINDOW_HOURS = 72
FAILED_SESSION_STREAK_LIMIT = 3
# 記事生成 (03) の session だけを見る。題名の ASIN は #9419 以降。
_ARTICLE_SESSION_PREFIX = "[wf03]"


def failing_sessions(sessions, now) -> set:
    """直近の session が FAILED_SESSION_STREAK_LIMIT 回続けて FAILED の ASIN を返す (#9410)。

    sessions: jules_quota_gate.py --sessions-out の行 (title / state / createTime)。
    ASIN ごとに新しい順へ並べ、先頭から FAILED が続く数を数える。FAILED 以外
    (空振りの COMPLETED・実行中・人間待ち) が挟まればそこで止める。
    """
    window = now - _dt.timedelta(hours=FAILED_SESSION_WINDOW_HOURS)
    by_asin: dict = {}
    for s in sessions or []:
        if not isinstance(s, dict):
            continue
        title = str(s.get("title") or "")
        if not title.startswith(_ARTICLE_SESSION_PREFIX):
            continue
        ts = _parse_ts(s.get("createTime"))
        if ts is None or ts < window:
            continue
        failed = str(s.get("state") or "").upper() == "FAILED"
        for a in set(re.findall(r"B0[A-Z0-9]{8}", title.upper())):
            by_asin.setdefault(a, []).append((ts, failed))
    out = set()
    for a, rows in by_asin.items():
        streak = 0
        for _, failed in sorted(rows, key=lambda r: r[0], reverse=True):
            if not failed:
                break
            streak += 1
        if streak >= FAILED_SESSION_STREAK_LIMIT:
            out.add(a)
    return out


def exclude_failing_sessions(existing, path=None, now=None) -> set:
    """FAILED が続いている ASIN を除外に足した集合を返す (#9410)。

    path は jules_quota_gate.py が書く JSON (既定は環境変数 JULES_RECENT_SESSIONS)。
    指定が無い・読めない (ゲートが fallback に倒れた・手動起動でゲートを通らない) ときは
    除外しない (fail-open)。
    """
    path = path if path is not None else os.environ.get("JULES_RECENT_SESSIONS", "")
    if not path:
        return set(existing)
    try:
        with open(path, encoding="utf-8") as f:
            rows = json.load(f)
        if not isinstance(rows, list):
            raise ValueError("session list is not a JSON array")
    except (OSError, ValueError) as e:
        _warn(f"failing session exclusion skipped (#9410): {e}")
        return set(existing)
    failing = failing_sessions(rows, now or _dt.datetime.now(_dt.timezone.utc))
    failing -= set(existing)
    if failing:
        _warn(f"sessions keep failing (#9410): {len(failing)} {sorted(failing)[:10]} "
              f"— 直近 {FAILED_SESSION_WINDOW_HOURS} 時間で {FAILED_SESSION_STREAK_LIMIT} 回"
              f"続けて FAILED。pick から外している。理由は Jules の dashboard で確かめ、"
              f"直せなければ blocklist に入れる")
    return set(existing) | failing


def pick_from_repo(existing, seed) -> list:
    """作業ツリーのデータ (cwd = リポジトリ直下) を読んで ``select_candidates`` を呼ぶ。"""
    existing = exclude_recently_failed(existing)
    existing = exclude_failing_sessions(existing)
    with open("data/raw/amazon.json", encoding="utf-8") as f:
        items = json.load(f).get("items", [])
    try:
        existing_class_counts = candidate_priority.existing_browse_counts(items, set(existing))
    except Exception as e:  # 集計の失敗で pick を止めない
        _warn(f"existing browse counts skipped: {e}")
        existing_class_counts = {}
    try:
        import rewrite_queue as rq
        rewrite_candidates = rq.pending_rewrite_candidates("data/articles")
    except Exception as e:
        _warn(f"rewrite candidate injection skipped: {e}")
        rewrite_candidates = None
    try:
        import score_per_asin_info as scorer
    except Exception as e:
        _warn(f"info scoring skipped, no defer applied: {e}")
        scorer = None
    try:
        import product_image

        def has_amazon_item(a):
            return product_image.has_amazon_item("data/raw/per_asin", a)
    except Exception as e:  # 判定できなければ従来どおり (pick を止めない)
        _warn(f"first-party amazon data check skipped: {e}")
        has_amazon_item = None
    try:
        import genre_gate

        def genre_flagged(a):
            return genre_gate.is_flagged_snapshot("data/raw/per_asin", a)
    except Exception as e:  # 判定できなければ従来どおり (pick を止めない)
        _warn(f"genre check skipped: {e}")
        genre_flagged = None
    try:
        import same_product_guard
        same_product = same_product_guard.make_checker(
            same_product_guard.build_index(), items, decider=same_product_guard.decider_from_env())
    except Exception as e:  # 判定できなければ従来どおり (pick を止めない)
        _warn(f"same product check skipped: {e}")
        same_product = None
    return select_candidates(
        items, existing, load_ranking_pool(), load_first_party_pool(),
        rewrite_candidates, seed, scorer,
        first_party_cap=int(os.environ.get("FIRST_PARTY_PICKS_PER_RUN", "2")),
        rewrite_cap=int(os.environ.get("REWRITE_PICKS_PER_RUN", "2")),
        has_amazon_item=has_amazon_item,
        genre_flagged=genre_flagged,
        blocked=load_blocklist() | load_quarantine(),
        recent_character_counts=candidate_priority.load_recent_character_counts(),
        existing_class_counts=existing_class_counts,
        has_browse_nodes=any(isinstance(i, dict) and "browse_nodes" in i for i in items),
        cluster_cap=int(os.environ.get("CLUSTER_PICKS_PER_RUN", "3")),
        same_product=same_product,
    )
