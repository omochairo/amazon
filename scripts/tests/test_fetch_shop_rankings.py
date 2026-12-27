"""店の売れ筋を集めるスクリプト。通信はしない。"""
import datetime
import json
import pathlib
import sys

import requests

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import fetch_shop_rankings as F  # noqa: E402

RAKUTEN = {"Items": [{"rank": 1, "itemCode": "shop:1", "itemName": "題" * 200, "itemPrice": 100, "reviewCount": 3},
                     {"Item": {"rank": 2, "itemCode": "shop:2", "itemName": "二つ目"}}, {"rank": 3, "itemName": "番号なし"}]}
YAHOO = {"high_rating_trend_ranking": {"ranking_data": [
    {"rank": 1, "item_information": {"name": "一つ目", "code": "a1", "regular_price": 5}, "review": {"count": 9}, "seller": {"id": "s"}},
    {"rank": 2, "item_information": {"name": "店なし", "code": "a2"}}]}}
WORDS = {"keyword_ranking": {"ranking_data": [{"rank": 1, "pre_rank": 4, "query": "語"}, {"rank": 2}]}}


class Reply:
    def __init__(self, code, body=None):
        self.status_code, self.body = code, body

    def json(self):
        if self.body is None:
            raise ValueError("not json")
        return self.body


class Session:
    def __init__(self, *replies):
        self.replies, self.calls = list(replies), []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append((url, params))
        r = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(r, Exception):
            raise r
        return r


def client(*replies):
    slept = []
    c = F.Client({"key": "SECRET"}, {}, 1.0, session=Session(*replies), sleep=slept.append, clock=lambda: 0.0)
    c.slept = slept
    return c


def test_rows_are_read_from_each_api():
    r = F.rakuten_items(client(Reply(200, RAKUTEN)), "1", 2)
    assert [x["code"] for x in r] == ["shop:1", "shop:2"] and len(r[0]["title"]) == F.TITLE_MAX
    y = F.yahoo_items(client(Reply(200, YAHOO)), "1", 50)
    assert [(x["code"], x["reviews"]) for x in y] == [("s:a1", 9)]
    assert F.yahoo_words(client(Reply(200, WORDS)), "1", 100) == [{"rank": 1, "word": "語", "before": 4}]


def test_retry_only_when_it_can_help():
    c = client(Reply(429), Reply(503), Reply(200, RAKUTEN))
    assert c.get("u") == RAKUTEN and len(c.session.calls) == 3
    c = client(Reply(400))
    assert c.get("u") is None and len(c.session.calls) == 1
    c = client(Reply(200))                    # 200 なのに JSON でない
    assert c.get("u") is None and len(c.session.calls) == F.TRIES
    c = client(Reply(200, []), Reply(200, RAKUTEN))      # JSON でも形が違う
    assert c.get("u") == RAKUTEN and c.slept == [4, 1.0]


def test_a_dead_shop_is_not_called_forever():
    c = client(Reply(503))
    assert [c.get("u") for _ in range(10)] == [None] * 10
    assert len(c.session.calls) == F.GIVE_UP * F.TRIES
    c = client(Reply(400), Reply(400), Reply(200, RAKUTEN), Reply(400))      # 途中で取れたら数え直す
    assert [bool(c.get("u")) for _ in range(6)] == [False, False, True, False, False, False]
    assert len(c.session.calls) == 6


def test_the_key_is_not_printed(capsys):
    c = client(requests.ConnectionError("https://x/?key=SECRET"))
    assert c.get("u") is None
    out = capsys.readouterr()
    assert "SECRET" not in out.out + out.err and "ConnectionError" in out.err


def test_collect_counts_empty_answers_and_missing_keys_as_failures():
    targets = {"rakuten": [{"id": 1, "pages": 2}], "yahoo": [{"id": 2}], "yahoo_words": [{"id": 2}]}
    data, count = F.collect(targets, client(Reply(200, RAKUTEN), Reply(200, {"Items": []})), None)
    assert count == {"rakuten": [1, 1], "yahoo": [0, 1], "yahoo_words": [0, 1]}
    assert list(data["rakuten"]) == ["1"] and not data["yahoo"]
    bad = F.problems(count)
    assert any("yahoo " in b for b in bad) and any("4 回のうち 3 回" in b for b in bad)


def test_problems():
    assert F.problems({"rakuten": [9, 1], "yahoo": [5, 0]}) == []
    assert F.problems({"rakuten": [0, 0]}) == ["集めるカテゴリが 1 つも無い"]
    assert len(F.problems({"rakuten": [9, 0], "yahoo": [0, 0]})) == 1      # 一覧の書き間違いで片方の店が消えた


def test_slot_names_come_around():
    day = datetime.date(2026, 12, 28)
    names = {F.slot(day + datetime.timedelta(days=n)) for n in range(F.SLOTS)}
    assert len(names) == F.SLOTS and F.slot(day + datetime.timedelta(days=F.SLOTS)) == F.slot(day)


def test_main_writes_what_it_got_and_fails_loudly(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(F, "OUT_DIR", tmp_path)
    assert F.main() == 1                      # 一覧が無い
    (tmp_path / "targets.json").write_text(json.dumps({"rakuten": [{"id": "777"}], "yahoo": [{"id": "888"}]}), encoding="utf-8")
    for k in ("RAKUTEN_APP_ID", "RAKUTEN_ACCESS_KEY"):
        monkeypatch.setenv(k, "x")
    monkeypatch.delenv("YAHOO_CLIENT_ID", raising=False)
    monkeypatch.setattr(F, "rakuten_items", lambda c, g, p: [{"rank": 1, "code": "s:1", "title": "ひみつの商品"}])
    assert F.main() == 1                      # Yahoo の鍵が無い。楽天の分は書く
    saved = [json.loads(p.read_text(encoding="utf-8")) for p in tmp_path.glob("day-*.json")]
    assert len(saved) == 1 and saved[0]["rakuten"]["777"][0]["title"] == "ひみつの商品"
    log = "".join(capsys.readouterr())
    assert "ひみつの商品" not in log and "777" not in log and "888" not in log
