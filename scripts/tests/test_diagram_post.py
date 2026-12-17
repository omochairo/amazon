"""scripts/diagram_post.py の選び方・本文・状態の書き方。外部 API は呼ばない。"""
from __future__ import annotations

import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import diagram_post as dp  # noqa: E402
import fetch_engagement_metrics as fem  # noqa: E402
from _x_text import X_LIMIT, weighted_len  # noqa: E402

ALT = "集中力が育つ！ドミノの選び方の図解。木製ドミノのいいところ・人気の木製ドミノ3選・自動のドミノトレインを1枚にまとめた"


def _media(slug, mid, mime="image/jpeg"):
    return {"id": mid, "slug": slug, "alt_text": ALT, "mime_type": mime,
            "source_url": f"https://omcha.jp/wp-content/uploads/2026/12/{slug}.jpg"}


def _post(pid, slug, embedded=True, status="publish"):
    img = f"https://omcha.jp/wp-content/uploads/2026/12/{slug}-zukai-768x1024.jpg" if embedded else ""
    return {"id": pid, "link": f"https://omcha.jp/{slug}/", "status": status,
            "title": {"rendered": f"{slug} の記事 &amp; 比較"},
            "content": {"rendered": f"<p>本文</p><img src=\"{img}\">"}}


def _fake_get(media, posts):
    def get(url):
        if "/media?" in url:
            return media if "page=1&" in url or url.endswith("page=1") else []
        if "/categories?" in url:
            return [{"id": 7, "name": "遊べる施設・旅行"}]
        slug = url.split("slug=")[1].split("&")[0]
        return [posts[slug]] if slug in posts else []
    return get


def test_compose_from_alt():
    head, rest = dp.compose(ALT, "題")
    assert head == "集中力が育つ！ドミノの選び方"
    assert rest == "木製ドミノのいいところ・人気の木製ドミノ3選・自動のドミノトレインを1枚の図解にまとめました。"


def test_compose_falls_back_to_title():
    head, rest = dp.compose("ただの説明", "【比較】&amp; <b>題</b>")
    assert head == "【比較】& 題"
    assert rest == "1枚の図解にまとめました。"


def test_link_for_adds_utm_per_channel():
    assert dp.link_for("https://omcha.jp/a/", "x") == \
        "https://omcha.jp/a/?utm_source=x&utm_medium=social&utm_campaign=zukai"
    assert dp.link_for("https://omcha.jp/a/?p=1", "threads").startswith("https://omcha.jp/a/?p=1&utm_source=threads")


def test_build_post_fits_limits_and_keeps_link():
    link = dp.link_for("https://omcha.jp/" + "a" * 40 + "/", "x")
    full = dp.build_post("x", "長い見出し" * 10, "説明" * 80, link)
    assert weighted_len(full) <= X_LIMIT and full.endswith(link)
    bs = dp.build_post("bluesky", "見出し", "説明" * 200, link)
    assert len(bs) <= 300 and bs.endswith(link) and "説明" not in bs
    normal = dp.build_post("threads", "見出し", "説明。", link)
    assert normal == f"📌 見出し\n\n説明。\n\n{link}"


def test_pick_skips_posted_unembedded_and_unpublished():
    media = [_media("a-zukai", 1), _media("b-zukai", 2), _media("c-zukai-2", 3), _media("d-zukai", 4),
             _media("e-zukai", 5, mime="image/png"), _media("f-zukai-summary", 6)]
    posts = {"a": _post(10, "a"), "b": _post(20, "b", embedded=False), "c": _post(30, "c", status="draft"),
             "d": _post(40, "d")}
    state = {"posted": {"10": {"slug": "a"}}}
    m, art = dp.pick(state, get=_fake_get(media, posts))
    assert art["id"] == 40 and m["id"] == 4


def test_pick_none_when_all_done():
    media = [_media("a-zukai", 1)]
    assert dp.pick({"posted": {"10": {"slug": "a"}}}, get=_fake_get(media, {"a": _post(10, "a")})) is None


def test_merge_posted_absorbs_without_overwriting():
    s = dp.merge_posted({"posted": {"1": {"slug": "a"}}},
                        [{"posted": {"1": {"slug": "x"}, "2": {"slug": "b"}}}])
    assert s["posted"] == {"1": {"slug": "a"}, "2": {"slug": "b"}}


def _run_live(monkeypatch, tmp_path, results):
    media = [_media("d-zukai", 4)]
    posts = {"d": _post(40, "d")}
    monkeypatch.setattr(dp, "_get_json", _fake_get(media, posts))
    monkeypatch.setattr(dp.probe, "fetch_image", lambda url: (b"\xff\xd8jpeg", "image/jpeg"))
    monkeypatch.setattr(dp, "post_x", lambda *a: results.get("x"))
    monkeypatch.setattr(dp, "post_threads", lambda *a: ({"post_id": results["threads"], "reply_id": None}
                                                        if results.get("threads") else None))
    monkeypatch.setattr(dp, "post_bluesky", lambda *a: results.get("bluesky"))
    monkeypatch.setattr(dp, "post_pinterest", lambda *a: results.get("pinterest_args", []).append(a)
                        or results.get("pinterest"))
    state = tmp_path / "s.json"
    state.write_text(json.dumps({"posted": {}}), encoding="utf-8")
    # pick() は既定引数の get を使うので、モジュールの _get_json を差し替えたものを渡す
    monkeypatch.setattr(dp, "pick", lambda st, get=None, _p=dp.pick: _p(st, get=dp._get_json))
    rc = dp.main(["--live", "--state", str(state)])
    return rc, json.loads(state.read_text(encoding="utf-8"))


def test_live_records_partial_success(monkeypatch, tmp_path):
    rc, st = _run_live(monkeypatch, tmp_path, {"x": "bx1", "threads": None, "bluesky": "at://u"})
    assert rc == 0
    rec = st["posted"]["40"]
    assert rec["slug"] == "d" and rec["x"]["post_id"] == "bx1" and rec["threads"] is None
    assert rec["bluesky"]["uri"] == "at://u" and rec["bluesky"]["variant"] in dp.TEXT_VARIANTS
    assert "utm_source=x" in rec["x"]["text"]
    assert f"utm_content={rec['x']['variant']}" in rec["x"]["text"]


def test_variant_for_rotates_by_day():
    from datetime import date, timedelta
    d = date(2026, 12, 10)
    xs = [dp.variant_for("x", d + timedelta(days=i)) for i in range(4)]
    ts = [dp.variant_for("threads", d + timedelta(days=i)) for i in range(3)]
    assert set(xs) == set(dp.TEXT_VARIANTS) and xs[0] == xs[2]
    assert sorted(ts) == sorted(dp.THREADS_VARIANTS)
    assert dp.variant_for("x", d) == dp.variant_for("x", d)


def test_compose_variants():
    art = "https://omcha.jp/a/"
    body, reply = dp.compose_variant("threads", "head", "見出し", "要点。", "記事の題？", art)
    assert body.startswith("📌 見出し") and body.endswith("utm_content=head") and reply is None
    body, reply = dp.compose_variant("threads", "title", "見出し", "要点。", "記事の題？", art)
    assert body.startswith("記事の題？\n\n要点。") and "utm_content=title" in body and reply is None
    body, reply = dp.compose_variant("threads", "title_reply", "見出し", "要点。", "記事の題？", art)
    assert body == "記事の題？\n\n要点。" and "http" not in body
    assert reply.endswith(dp.link_for(art, "threads", "title_reply"))
    long_body, _ = dp.compose_variant("bluesky", "title", "見", "説" * 300, "題" * 50, art)
    assert len(long_body) <= 300 and long_body.endswith("utm_content=title")


def test_live_threads_reply_recorded(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(dp, "variant_for", lambda c, d: "title_reply" if c == "threads" else "title")
    monkeypatch.setattr(dp, "_get_json", _fake_get([_media("d-zukai", 4)], {"d": _post(40, "d")}))
    monkeypatch.setattr(dp.probe, "fetch_image", lambda url: (b"\xff\xd8jpeg", "image/jpeg"))
    monkeypatch.setattr(dp, "post_x", lambda *a: None)
    monkeypatch.setattr(dp, "post_bluesky", lambda *a: None)
    monkeypatch.setattr(dp, "post_pinterest", lambda *a: None)
    monkeypatch.setattr(dp, "post_threads", lambda *a: calls.append(a) or {"post_id": "t1", "reply_id": "r1"})
    monkeypatch.setattr(dp, "pick", lambda st, get=None, _p=dp.pick: _p(st, get=dp._get_json))
    state = tmp_path / "s.json"
    state.write_text(json.dumps({"posted": {}}), encoding="utf-8")
    assert dp.main(["--live", "--state", str(state)]) == 0
    rec = json.loads(state.read_text(encoding="utf-8"))["posted"]["40"]["threads"]
    assert rec == {"post_id": "t1", "text": calls[0][0], "variant": "title_reply", "reply_id": "r1"}
    assert "http" not in calls[0][0] and "utm_content=title_reply" in calls[0][3]


def test_post_threads_reply_failure_keeps_post(monkeypatch):
    import notify_threads as nt
    monkeypatch.setenv("THREADS_ACCESS_TOKEN", "t")
    monkeypatch.setenv("THREADS_USER_ID", "u")
    monkeypatch.setattr(dp, "_post_threads_image", lambda *a: "t1")
    monkeypatch.setattr(nt, "create_container", lambda *a, **k: {"_http_error": {"status": 400, "body": {}}})
    assert dp.post_threads("本文", "https://i", "alt", "返信") == {"post_id": "t1", "reply_id": None}
    assert dp.post_threads("本文", "https://i", "alt") == {"post_id": "t1", "reply_id": None}

    def boom(*a, **k):
        raise TimeoutError
    monkeypatch.setattr(nt, "create_container", boom)
    assert dp.post_threads("本文", "https://i", "alt", "返信") == {"post_id": "t1", "reply_id": None}


def test_live_exception_in_one_channel_keeps_others(monkeypatch, tmp_path):
    def boom(*a):
        raise TimeoutError("token=secret")
    media = [_media("d-zukai", 4)]
    monkeypatch.setattr(dp, "_get_json", _fake_get(media, {"d": _post(40, "d")}))
    monkeypatch.setattr(dp.probe, "fetch_image", lambda url: (b"\xff\xd8jpeg", "image/jpeg"))
    monkeypatch.setattr(dp, "post_x", lambda *a: "bx1")
    monkeypatch.setattr(dp, "post_threads", boom)
    monkeypatch.setattr(dp, "post_bluesky", lambda *a: None)
    monkeypatch.setattr(dp, "post_pinterest", lambda *a: None)
    monkeypatch.setattr(dp, "pick", lambda st, get=None, _p=dp.pick: _p(st, get=dp._get_json))
    state = tmp_path / "s.json"
    state.write_text(json.dumps({"posted": {}}), encoding="utf-8")
    assert dp.main(["--live", "--state", str(state)]) == 0
    rec = json.loads(state.read_text(encoding="utf-8"))["posted"]["40"]
    assert rec["x"]["post_id"] == "bx1" and rec["threads"] is None


def test_live_all_failed_does_not_record(monkeypatch, tmp_path):
    rc, st = _run_live(monkeypatch, tmp_path, {})
    assert rc == 1 and st["posted"] == {}


def test_board_for_by_category():
    assert dp.board_for(["遊べる施設・旅行", "おもちゃ図鑑"]) == dp.PIN_BOARD_OUTING
    assert dp.board_for(["子育て悩みの知恵袋", "出産前の悩み"]) == dp.PIN_BOARD_PARENTING
    assert dp.board_for(["子育て悩みの知恵袋", "おもちゃ図鑑"]) == dp.PIN_BOARD_TOYS
    assert dp.board_for([]) == dp.PIN_BOARD_TOYS


def _run_with_pinned(monkeypatch, tmp_path, x_result):
    calls = []
    monkeypatch.setattr(dp, "_get_json", _fake_get([_media("d-zukai", 4)], {"d": _post(40, "d")}))
    monkeypatch.setattr(dp.probe, "fetch_image", lambda url: (b"\xff\xd8jpeg", "image/jpeg"))
    monkeypatch.setattr(dp, "post_x", lambda *a: x_result)
    monkeypatch.setattr(dp, "post_threads", lambda *a: None)
    monkeypatch.setattr(dp, "post_bluesky", lambda *a: None)
    monkeypatch.setattr(dp, "post_pinterest", lambda *a: calls.append(a) or "dup")
    monkeypatch.setattr(dp, "pick", lambda st, get=None, _p=dp.pick: _p(st, get=dp._get_json))
    state = tmp_path / "s.json"
    pinned = {"post_id": "pin0", "board": dp.PIN_BOARD_TOYS}
    state.write_text(json.dumps({"posted": {}, "pinterest_already": {"40": pinned}}), encoding="utf-8")
    rc = dp.main(["--live", "--state", str(state)])
    return rc, json.loads(state.read_text(encoding="utf-8")), calls, pinned


def test_live_skips_pinterest_already_pinned(monkeypatch, tmp_path):
    rc, st, calls, pinned = _run_with_pinned(monkeypatch, tmp_path, "bx1")
    assert rc == 0 and calls == []
    assert st["posted"]["40"]["pinterest"] == pinned and st["posted"]["40"]["x"]["post_id"] == "bx1"


def test_live_pinned_alone_is_not_success(monkeypatch, tmp_path):
    rc, st, calls, _ = _run_with_pinned(monkeypatch, tmp_path, None)
    assert rc == 1 and calls == [] and st["posted"] == {}


def test_category_names_none_on_failure():
    def boom(url):
        raise TimeoutError
    assert dp.category_names([1], get=boom) is None
    assert dp.category_names([], get=boom) == []


def test_build_post_pinterest_has_no_link():
    link = dp.link_for("https://omcha.jp/a/", "pinterest")
    full = dp.build_post("pinterest", "見出し", "説明。", link)
    assert full == "📌 見出し\n\n説明。" and link not in full


def test_live_pinterest_records_board_and_link(monkeypatch, tmp_path):
    results = {"pinterest": "pin1", "pinterest_args": []}
    posts = {"d": dict(_post(40, "d"), categories=[7])}
    monkeypatch.setattr(dp, "_get_json", _fake_get([_media("d-zukai", 4)], posts))
    monkeypatch.setattr(dp.probe, "fetch_image", lambda url: (b"\xff\xd8jpeg", "image/jpeg"))
    for name in ("post_x", "post_threads", "post_bluesky"):
        monkeypatch.setattr(dp, name, lambda *a: None)
    monkeypatch.setattr(dp, "post_pinterest", lambda *a: results["pinterest_args"].append(a) or "pin1")
    monkeypatch.setattr(dp, "pick", lambda st, get=None, _p=dp.pick: _p(st, get=dp._get_json))
    state = tmp_path / "s.json"
    state.write_text(json.dumps({"posted": {}}), encoding="utf-8")
    assert dp.main(["--live", "--state", str(state)]) == 0
    rec = json.loads(state.read_text(encoding="utf-8"))["posted"]["40"]
    assert rec["pinterest"] == {"post_id": "pin1", "board": dp.PIN_BOARD_OUTING, "title": "d の記事 & 比較"}
    full, image_url, alt, title, link, board = results["pinterest_args"][0]
    assert "utm_source=pinterest" in link and link not in full and board == dp.PIN_BOARD_OUTING
    assert title == "d の記事 & 比較"   # 題は記事タイトル (navi-brain#273)
    assert dp.PIN_BOARD_PHRASES[dp.PIN_BOARD_OUTING] in full and "おもちゃいろ" in full


def test_pin_description():
    d = dp.pin_description("年齢で選ぶ！アドベントカレンダー7種", "A・Bを1枚の図解にまとめました。", dp.PIN_BOARD_TOYS)
    assert d.startswith("年齢で選ぶ！アドベントカレンダー7種。A・B")
    assert dp.PIN_BOARD_PHRASES[dp.PIN_BOARD_TOYS] in d and "http" not in d
    assert dp.pin_description("楽しむコツ！", "", "").startswith("楽しむコツ！\n\n")
    assert len(dp.pin_description("見", "説" * 600, dp.PIN_BOARD_TOYS)) <= dp.probe.PINTEREST_TEXT_LIMIT


def test_metrics_reads_diagram_rows(tmp_path):
    p = tmp_path / "d.json"
    p.write_text(json.dumps({"posted": {
        "40": {"slug": "d", "published_at": "2026-12-10T03:00:00+00:00",
               "x": {"post_id": "bx1", "text": "t"}, "threads": None, "bluesky": {"uri": "at://u"}},
    }}), encoding="utf-8")
    xr = fem.load_diagram_rows(p, "x")
    assert xr == [{"id": "diagram-x-40", "post_id": "bx1", "published_at": "2026-12-10T03:00:00+00:00",
                   "category": "diagram", "subcategory": "d", "text": "t", "variant": None, "trial": False}]
    assert fem.load_diagram_rows(p, "threads") == []
    assert fem.load_diagram_rows(tmp_path / "none.json", "x") == []


# ---------------------------------------------------------------- 季節外れの後回し (navi-brain#273)

def _smedia(slug, mid, alt):
    m = _media(slug, mid)
    m["alt_text"] = alt
    return m


def test_off_season_summer_in_december():
    import datetime as dt
    dec = dt.date(2026, 12, 17)
    jun = dt.date(2027, 6, 1)
    ukiwa = _smedia("kids-ukiwa-osusume-ranking-zukai", 1, "安全に楽しむ！子ども浮き輪の選び方の図解")
    assert dp.off_season(ukiwa, dec) == "夏"
    assert dp.off_season(ukiwa, jun) is None
    plain = _smedia("domino-zukai", 2, ALT)
    assert dp.off_season(plain, dec) is None


def test_off_season_event_beats_general_and_year_wrap():
    import datetime as dt
    xmas = _smedia("christmas-present-elementary-ranking-zukai", 1, "冬に贈る小学生のクリスマスの図解")
    assert dp.off_season(xmas, dt.date(2026, 12, 24)) is None
    assert dp.off_season(xmas, dt.date(2026, 12, 26)) == "クリスマス"   # 「冬」があっても行事の時期で決める
    pool = _smedia("risonare-pool-zukai", 2, "冬も水遊び！プールの図解")
    assert dp.off_season(pool, dt.date(2026, 12, 17)) is None             # 夏・冬のどちらかが時期内
    newyear = _smedia("otoshidama-zukai", 3, "お年玉の図解")
    assert dp.off_season(newyear, dt.date(2027, 1, 10)) is None           # 12-01〜01-15 の年またぎ
    assert dp.off_season(newyear, dt.date(2027, 1, 20)) == "お正月"


def test_pick_defers_off_season_then_falls_back():
    import datetime as dt
    dec = dt.date(2026, 12, 17)
    media = [_smedia("ukiwa-zukai", 1, "子ども浮き輪の選び方の図解"), _smedia("domino-zukai", 2, ALT)]
    posts = {"ukiwa": _post(10, "ukiwa"), "domino": _post(20, "domino")}
    m, art = dp.pick({"posted": {}}, get=_fake_get(media, posts), today=dec)
    assert art["id"] == 20                         # 新しい浮き輪より、時期内のドミノが先
    m, art = dp.pick({"posted": {"20": {"slug": "domino"}}}, get=_fake_get(media, posts), today=dec)
    assert art["id"] == 10                         # 時期内が尽きたら季節外れも出す


def test_off_season_ignores_lookalike_words():
    import datetime as dt
    jun = dt.date(2027, 6, 1)
    dec = dt.date(2026, 12, 17)
    for slug, alt in [("ring-fit-adventure-zukai", "冒険の図解"),
                      ("frozen-elsa-zukai", "アナと雪の女王のおもちゃの図解"),
                      ("zoo-zukai", "入園料と回り方の図解"),
                      ("husky-zukai", "ハスキーのぬいぐるみの図解")]:
        assert dp.off_season(_smedia(slug, 1, alt), jun) is None, slug
    assert dp.off_season(_smedia("ballpool-zukai", 1, "ボールプールの図解"), dec) is None


def test_off_season_winter_leap_day():
    import datetime as dt
    kotatsu = _smedia("kotatsu-zukai", 1, "こたつで遊ぶ図解")
    assert dp.off_season(kotatsu, dt.date(2028, 2, 29)) is None
    assert dp.off_season(kotatsu, dt.date(2028, 3, 1)) == "冬"


def test_pick_deferred_has_own_lookup_budget(monkeypatch):
    import datetime as dt
    monkeypatch.setattr(dp, "MAX_ARTICLE_LOOKUPS", 2)
    media = [_smedia(f"gone{i}-zukai", i, ALT) for i in range(3)] + [_smedia("ukiwa-zukai", 9, "浮き輪の図解")]
    posts = {"ukiwa": _post(90, "ukiwa")}          # 時期内の 3 本は記事が無い
    m, art = dp.pick({"posted": {}}, get=_fake_get(media, posts), today=dt.date(2026, 12, 17))
    assert art["id"] == 90


def test_pick_puts_timely_event_first_by_deadline():
    import datetime as dt
    day = dt.date(2026, 12, 18)
    media = [_smedia("domino-zukai", 1, ALT),
             _smedia("otoshidama-zukai", 2, "お年玉の図解"),
             _smedia("christmas-present-2years-ranking-zukai", 3, "2歳のクリスマスの図解")]
    posts = {"domino": _post(10, "domino"), "otoshidama": _post(20, "otoshidama"),
             "christmas-present-2years-ranking": _post(30, "christmas-present-2years-ranking")}
    m, art = dp.pick({"posted": {}}, get=_fake_get(media, posts), today=day)
    assert art["id"] == 30                         # 12-24 で終わるクリスマスが、お正月や新しい図解より先
    m, art = dp.pick({"posted": {"30": {"slug": "christmas-present-2years-ranking"}}},
                     get=_fake_get(media, posts), today=day)
    assert art["id"] == 20
    m, art = dp.pick({"posted": {}}, get=_fake_get(media, posts), today=dt.date(2026, 12, 26))
    assert art["id"] == 20                         # クリスマスは後回し、お正月は時期内


def test_timely_event_ignores_general_seasons():
    import datetime as dt
    assert dp.timely_event(_smedia("kotatsu-zukai", 1, "こたつの図解"), dt.date(2026, 12, 17)) is None
    assert dp.timely_event(_smedia("otoshidama-zukai", 1, "お年玉の図解"), dt.date(2026, 12, 17)) == ("お正月", 29)
