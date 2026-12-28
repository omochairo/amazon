"""紙の絵本の試し (navi-brain#278): 一覧の本だけが、必要な入口を通る。"""
import json
import pathlib
import re
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import append_census_history as census  # noqa: E402
import article_pick  # noqa: E402
import build_jules_prompt as bjp  # noqa: E402
import fetch_third_party_sources as tp  # noqa: E402
import genre_gate  # noqa: E402
import picture_book_trial as pbt  # noqa: E402
import record_asin_origin  # noqa: E402
import writer_lane  # noqa: E402

BOOK_NODE = [{"id": "1", "name": "絵本", "root": "本"}]
BOOK = "4834000826"
OTHER_BOOK = "4834008924"  # 一覧に無い本


def test_list_is_small_and_valid_isbn10():
    a = pbt.asins()
    assert 20 <= len(a) <= 30 and len(set(a)) == len(a)
    for x in a:
        assert sum((10 - i) * (10 if c == "X" else int(c)) for i, c in enumerate(x)) % 11 == 0, x
        assert pbt.search_query(x).endswith(" 絵本") and len(pbt.search_query(x)) > 3


def test_unreadable_list_means_no_trial(monkeypatch, tmp_path):
    monkeypatch.setattr(pbt, "PATH", tmp_path / "none.yaml")
    assert pbt.asins() == () and not pbt.is_trial(BOOK) and pbt.search_query(BOOK) == ""


def test_genre_gate_passes_only_listed_books():
    assert genre_gate.classify_genre(BOOK_NODE, asin=BOOK)[0] == "pass"
    assert genre_gate.classify_genre(BOOK_NODE, asin=OTHER_BOOK)[0] == "flag"


def test_automatic_pick_still_ignores_books():
    assert article_pick._valid_asins([BOOK, "B0ABCDEFGH"]) == ["B0ABCDEFGH"]


def test_lane_accepts_listed_books_only(monkeypatch):
    seen = []
    monkeypatch.setattr(writer_lane, "cmd_run", lambda args, env: seen.append(args.asin) or 0)
    assert writer_lane.main(["run", "--state-dir", "x", "--asin", BOOK, "B0ABCDEFGH"]) == 0
    assert seen == [[BOOK, "B0ABCDEFGH"]]
    with pytest.raises(SystemExit):
        writer_lane.main(["run", "--state-dir", "x", "--asin", OTHER_BOOK])


def test_forced_pick_marks_pool_and_skips_written_books(monkeypatch):
    done = pbt.asins()[0]
    monkeypatch.setattr(pbt, "without_article", lambda *a: [x for x in pbt.asins() if x != done])
    got = writer_lane.pick(None, [], None, "r", [done, BOOK, "B0ABCDEFGH"])
    assert [(o["asin"], o["pool"]) for o in got] == [(BOOK, pbt.POOL), ("B0ABCDEFGH", "")]


def test_without_article_reads_isbn_file_names(tmp_path):
    (tmp_path / f"2026-12-26-{BOOK}.json").write_text("{}", encoding="utf-8")
    (tmp_path / f"2026-12-26-{pbt.asins()[1]}.seo.json").write_text("{}", encoding="utf-8")
    left = pbt.without_article(tmp_path)
    assert BOOK not in left and len(left) == len(pbt.asins()) - 1


def test_origin_ledger_and_census_know_the_pool():
    rec = record_asin_origin.make_record(ts="t", run_id="r", workflow="w", asin=BOOK, pool=pbt.POOL,
                                         source_keyword=None)
    assert rec["pool"] == pbt.POOL
    assert census.classify_group(pbt.POOL) == census.GROUP_PICTURE_BOOK


def test_source_collection_takes_books_with_data_and_is_capped(monkeypatch, tmp_path):
    monkeypatch.setattr(tp, "PER_ASIN_DIR", tmp_path)
    monkeypatch.setattr(pbt, "without_article", lambda *a: list(pbt.asins()))
    assert tp._picture_book_waiting() == []  # 商品データが無いうちは枠を使わない
    for a in pbt.asins():
        (tmp_path / a).mkdir()
        (tmp_path / a / "amazon.json").write_text("{}", encoding="utf-8")
    assert tp._picture_book_waiting() == list(pbt.asins()[:tp.PICTURE_BOOK_MAX])
    (tmp_path / pbt.asins()[0] / tp.OUT_NAME).write_text("{}", encoding="utf-8")
    assert pbt.asins()[0] not in tp._picture_book_waiting()  # 集め終えた本は次に譲る


def test_prompt_note_is_for_paper_books_only():
    assert "紙の絵本" in bjp._paper_book_note(BOOK) and "引用しない" in bjp._paper_book_note(BOOK)
    assert bjp._paper_book_note("B0ABCDEFGH") == ""


def test_auto_merge_accepts_book_article_file_names():
    yml = (ROOT / ".github/workflows/05-jules-auto-merge.yml").read_text(encoding="utf-8")
    pat = re.search(r"grep -E '(data/articles/[^']+)'", yml).group(1)
    assert re.search(pat, f"data/articles/2026-12-26-{BOOK}.json")
    assert re.search(pat, "data/articles/2026-12-26-489325250X.json")
    assert re.search(pat, "data/articles/2026-12-26-B0ABCDEFGH.json")
    assert not re.search(pat, "data/articles/2026-12-26-B0ABCDEFGH.seo.json")


def test_census_counts_books_as_their_own_group():
    url = f"https://navi.omcha.jp/products/{BOOK.lower()}/"
    origin = {BOOK: pbt.POOL, pbt.asins()[0]: pbt.POOL, "B0ABCDEFGH": "demand"}
    got = census.compute_by_group([{"url": url}], [], set(origin), origin)
    assert got["picture_book"] == {"inspected": 2, "indexed": 1, "indexed_rate": 0.5}
    assert got["demand"]["indexed"] == 1
    assert "picture_book" not in census.compute_by_group([], [], {"B0ABCDEFGH"}, origin)


def _page(text, status="ok"):
    import source_pages
    return source_pages.Page(status, 200, text)


def _excerpts(monkeypatch, asin, text):
    monkeypatch.setattr(bjp, "_amazon_item", lambda a: {"title": "x"})
    url = "https://example.org/review"
    cand = {"third": [(url, "t")], "prior": [], "asin": asin, "news": set(), "first_party": set()}
    ex = bjp._fetch_excerpts(asin, [url], fetch=lambda u, timeout=None: _page(text))
    return bjp.citable_urls(cand, ex), bjp._excerpt_line(ex[url], strict=True, asin=asin)


@pytest.mark.parametrize("asin,text,ok", [
    (BOOK, "『ぐりとぐら』は中川李枝子さんの絵本です。", True),
    ("4494001015", "いない いない ばあ 松谷 みよ子 文", True),           # 分かち書き
    (BOOK, "ISBN 978-4-8340-0082-5 の本", True),
    ("4834008991", "きんぎょが にげた 福音館書店", True),                 # 長い題は出版社でもよい
    ("4834008533", "くだもの の栄養。福音館書店の本", False),              # 短い題は作者まで要る
    ("4834008533", "平山和子さんの『くだもの』は本物のよう", True),
    ("4893094319", "だるまさんがころんだの遊び方", False),
    (BOOK, "中川李枝子さんのほかの本", False),
])
def test_hiragana_titles_are_confirmed_by_title_and_author(monkeypatch, asin, text, ok):
    urls, line = _excerpts(monkeypatch, asin, text)
    assert bool(urls) is ok
    if line:
        assert ("抜粋 (システムが取得" in line) is ok or "語が見つからなかった" in line


def test_every_book_has_title_author_and_publisher():
    for a in pbt.asins():
        b = pbt._book(a)
        assert b["title"] and b["publisher"] and all(isinstance(x, str) and x for x in b["authors"]) and b["authors"]


@pytest.mark.parametrize("yml,ref", [
    ("05-jules-auto-merge.yml", f"add-article-{BOOK}-k8w-202612260230"),
    ("06-jules-lock-cleanup.yml", "ADD-ARTICLE-489325250X-K8W-202612260230")])
def test_lock_release_reads_isbn_from_branch(yml, ref):
    src = (ROOT / ".github/workflows" / yml).read_text(encoding="utf-8")
    pat = re.search(r"sed -nE 's/(\^add-article-[^/]+)/", src, re.IGNORECASE).group(1)
    assert re.match(pat, ref).group(1) == ref.split("-")[2]
    assert not re.match(pat, "add-article-B0ABCDEFGH-k8w-1")


def test_trial_books_are_typed_as_picture_book():
    # 種類が不明だと、値段が近いだけのおもちゃが比較カードに並ぶ。「くっついた」は工作に当たる
    import toy_type
    for a in pbt.asins():
        assert toy_type.classify_article({"product": {"asin": a, "name": pbt._book(a)["title"]}}, None) == ["picture_book"]
    assert toy_type.classify_article({"product": {"asin": "B0ABCDEFGH", "name": "ナーフ"}}, None) == ["action"]


def test_prompt_has_no_control_characters(monkeypatch):
    monkeypatch.setattr(bjp, "_paper_book_note", lambda a: "も\x00ちっこ\x7f")
    try:
        prompt = bjp.build_prompt(BOOK, today="2026-12-25", excerpts={})
    except FileNotFoundError:
        pytest.skip("jules/PROMPT_TEMPLATE.md が無い")
    assert "も ちっこ" in prompt and "\x00" not in prompt and "\x7f" not in prompt


def test_built_page_keeps_the_writers_title(tmp_path):
    # 「どこで買える？在庫と価格を…」「…の口コミ・最安値・対象年齢」の型にしない。おもちゃは変えない
    import shutil
    import subprocess
    src = next((ROOT / "data/articles").glob("*-4893094319.json"))
    title = json.loads(src.read_text(encoding="utf-8"))["title"]
    (tmp_path / "src").mkdir()
    shutil.copy(src, tmp_path / "src")
    subprocess.run([sys.executable, "-X", "utf8", "scripts/build_post.py", "--src", str(tmp_path / "src"),
                    "--dst", str(tmp_path / "out"), "--page-scores-out", str(tmp_path / "ps.json"),
                    "--format-log", str(tmp_path / "fl.json")], cwd=ROOT, check=True, capture_output=True)
    import yaml
    meta = yaml.safe_load(next((tmp_path / "out").glob("*.md")).read_text(encoding="utf-8").split("---\n")[1])
    assert meta["title"] == title
    assert "seo_title" not in meta
    assert meta["toy_types"] == ["picture_book"]


def test_prompt_does_not_offer_toys_to_compare_with():
    # 『いないいないばあ』の選び方が「絵本か、丸洗いできる歯固めか」になった
    book = "4494001015"
    try:
        prompt = bjp.build_prompt(book, today="2026-12-26", excerpts={})
    except FileNotFoundError:
        pytest.skip("jules/PROMPT_TEMPLATE.md が無い")
    comp = json.loads((ROOT / f"data/raw/per_asin/{book}/competitors.json").read_text(encoding="utf-8"))
    assert comp["competitors"], "候補が無いと何も確かめられない"
    assert all(c["name"] not in prompt for c in comp["competitors"])
    assert "おもちゃ・ベビー用品・キャラクターグッズとは比べない" in prompt
