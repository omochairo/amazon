"""scripts/probe_diagram_post.py の組み立てと流れ。外部 API は呼ばない。"""
from __future__ import annotations

import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import probe_diagram_post as pd  # noqa: E402

IMG = "https://omcha.jp/wp-content/uploads/2026/12/x-zukai.jpg"
LINK = "https://omcha.jp/uchino-akachan-sekaiichi-review/"


def _jpeg(w: int, h: int) -> bytes:
    # SOI + APP0 (長さ 16) + SOF0 だけの最小の JPEG ヘッダ
    app0 = b"\xff\xe0" + (16).to_bytes(2, "big") + b"JFIF\x00" + b"\x00" * 9
    sof0 = b"\xff\xc0" + (17).to_bytes(2, "big") + b"\x08" + h.to_bytes(2, "big") + w.to_bytes(2, "big") + b"\x03" + b"\x00" * 9
    return b"\xff\xd8" + app0 + sof0 + b"\xff\xd9"


def test_build_text_puts_link_last():
    assert pd.build_text(" 図解です ", LINK) == f"図解です\n\n{LINK}"


def test_check_text_limits():
    assert pd.check_text("x", pd.build_text("あ" * 100, LINK)) is None
    assert "X の上限" in pd.check_text("x", pd.build_text("あ" * 130, LINK))
    assert "Bluesky の上限" in pd.check_text("bluesky", pd.build_text("a" * 280, LINK))
    assert pd.check_text("threads", pd.build_text("あ" * 400, LINK)) is None


def test_link_facet_uses_utf8_bytes():
    full = pd.build_text("ぬいぐるみの図解", LINK)
    f = pd.link_facet(full, LINK)
    raw = full.encode("utf-8")
    assert raw[f["index"]["byteStart"]:f["index"]["byteEnd"]].decode("utf-8") == LINK
    assert f["features"][0]["uri"] == LINK


def test_jpeg_size():
    assert pd.jpeg_size(_jpeg(1200, 1600)) == (1200, 1600)
    assert pd.jpeg_size(b"\x89PNG....") is None


def test_buffer_input_draft_vs_live():
    d = pd.buffer_input("ch", "本文", IMG, "代替", live=False)
    assert d["saveToDraft"] is True
    assert d["assets"] == [{"image": {"url": IMG, "metadata": {"altText": "代替"}}}]
    assert pd.buffer_input("ch", "本文", IMG, "代替", live=True)["saveToDraft"] is False


def test_bluesky_record_has_image_alt_ratio_and_link():
    full = pd.build_text("図解", LINK)
    rec = pd.bluesky_record(full, LINK, {"$type": "blob"}, "代替", (1200, 1600))
    img = rec["embed"]["images"][0]
    assert rec["embed"]["$type"] == "app.bsky.embed.images"
    assert img["alt"] == "代替" and img["aspectRatio"] == {"width": 1200, "height": 1600}
    assert rec["facets"][0]["features"][0]["uri"] == LINK


def _args(channel, live=False):
    a = ["--channel", channel, "--image-url", IMG, "--link", LINK, "--text", "図解の本文", "--alt", "代替"]
    return a + (["--live"] if live else [])


def test_main_rejects_non_https():
    assert pd.main(["--channel", "x", "--image-url", "http://a/b.jpg", "--link", LINK,
                    "--text", "t", "--alt", "a"]) == 2


def test_main_stops_when_image_is_not_image(monkeypatch):
    monkeypatch.setattr(pd, "fetch_image", lambda url: (b"<html>", "text/html"))
    assert pd.main(_args("x")) == 1


def test_main_stops_on_empty_or_huge_image(monkeypatch):
    monkeypatch.setattr(pd, "fetch_image", lambda url: (b"", "image/jpeg"))
    assert pd.main(_args("x")) == 1
    monkeypatch.setattr(pd, "fetch_image", lambda url: (b"0" * (pd.IMAGE_MAX + 1), "image/jpeg"))
    assert pd.main(_args("x")) == 1


def test_main_x_draft_sends_draft(monkeypatch):
    import notify_buffer as nb
    monkeypatch.setattr(pd, "fetch_image", lambda url: (_jpeg(10, 20), "image/jpeg"))
    monkeypatch.setenv("BUFFER_ACCESS_TOKEN", "t")
    monkeypatch.setenv("BUFFER_X_CHANNEL_ID", "c")
    sent = {}

    def fake(token, query, variables):
        sent.update(variables["input"])
        return {"data": {"createPost": {"__typename": "PostActionSuccess", "post": {"id": "p1"}}}}
    monkeypatch.setattr(nb, "graphql_request", fake)
    assert pd.main(_args("x")) == 0
    assert sent["saveToDraft"] is True and sent["assets"][0]["image"]["url"] == IMG


def test_main_x_reports_buffer_error(monkeypatch):
    import notify_buffer as nb
    monkeypatch.setattr(pd, "fetch_image", lambda url: (_jpeg(10, 20), "image/jpeg"))
    monkeypatch.setenv("BUFFER_ACCESS_TOKEN", "t")
    monkeypatch.setenv("BUFFER_X_CHANNEL_ID", "c")
    monkeypatch.setattr(nb, "graphql_request", lambda *a: {"data": {"createPost": {
        "__typename": "InvalidInputError", "message": "bad asset"}}})
    assert pd.main(_args("x")) == 1


def test_main_bluesky_dry_uploads_but_does_not_post(monkeypatch):
    import notify_bluesky as nbs
    monkeypatch.setattr(pd, "fetch_image", lambda url: (_jpeg(10, 20), "image/jpeg"))
    monkeypatch.setenv("BLUESKY_IDENTIFIER", "me.bsky.social")
    monkeypatch.setenv("BLUESKY_APP_PASSWORD", "pw")
    monkeypatch.setattr(nbs, "create_session", lambda *a: {"accessJwt": "j", "did": "did:x"})
    monkeypatch.setattr(nbs, "upload_blob", lambda *a: {"blob": {"$type": "blob"}})
    posted = []
    monkeypatch.setattr(nbs, "create_record", lambda *a: posted.append(a) or {"uri": "at://x/y/z"})
    assert pd.main(_args("bluesky")) == 0
    assert posted == []
    assert pd.main(_args("bluesky", live=True)) == 0
    assert len(posted) == 1


def test_main_threads_dry_waits_for_finished_and_does_not_publish(monkeypatch):
    import io
    import json
    import notify_threads as nt
    monkeypatch.setattr(pd, "fetch_image", lambda url: (_jpeg(10, 20), "image/jpeg"))
    monkeypatch.setenv("THREADS_ACCESS_TOKEN", "t")
    monkeypatch.setenv("THREADS_USER_ID", "u")
    monkeypatch.setattr(pd.time, "sleep", lambda s: None)
    sent = {}
    monkeypatch.setattr(nt, "_post", lambda url, data: sent.update(data) or {"id": "c1"})
    statuses = iter(["IN_PROGRESS", "FINISHED"])

    class _Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False
    monkeypatch.setattr(pd.urllib.request, "urlopen",
                        lambda url, timeout=30: _Resp(json.dumps({"status": next(statuses)}).encode()))
    published = []
    monkeypatch.setattr(nt, "publish_container", lambda *a: published.append(a) or {"id": "t1"})
    assert pd.main(_args("threads")) == 0
    assert sent["media_type"] == "IMAGE" and sent["image_url"] == IMG and sent["alt_text"] == "代替"
    assert published == []


@pytest.mark.parametrize("channel", pd.CHANNELS)
def test_main_requires_env(monkeypatch, channel):
    for k in ("BUFFER_ACCESS_TOKEN", "BUFFER_X_CHANNEL_ID", "THREADS_ACCESS_TOKEN", "THREADS_USER_ID",
              "BLUESKY_IDENTIFIER", "BLUESKY_HANDLE", "BLUESKY_APP_PASSWORD"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(pd, "fetch_image", lambda url: (_jpeg(10, 20), "image/jpeg"))
    assert pd.main(_args(channel)) == 2


# ---------------------------------------------------------------- Pinterest

def _fake_buffer(sent, boards=({"serviceId": "b1", "name": "知育"}, {"serviceId": "b2", "name": "図解"})):
    def fake(token, query, variables):
        if "organizations" in query:
            return {"data": {"account": {"organizations": [{"id": "o1"}]}}}
        if "channels(" in query:
            return {"data": {"channels": [{"id": "cx", "service": "twitter", "name": "x"},
                                          {"id": "cp", "service": "pinterest", "name": "pin"}]}}
        if "PinterestMetadata" in query:
            assert variables["id"] == "cp"
            return {"data": {"channel": {"metadata": {"boards": list(boards)}}}}
        sent.update(variables["input"])
        return {"data": {"createPost": {"__typename": "PostActionSuccess", "post": {"id": "p9"}}}}
    return fake


def test_pinterest_text_has_no_link_and_title_from_first_line():
    assert pd.build_text("📌 見出し\n\n説明", LINK, "pinterest") == "📌 見出し\n\n説明"
    assert pd.pin_title(None, "📌 見出し\n\n説明") == "見出し"
    assert pd.pin_title("題", "x") == "題"
    assert len(pd.pin_title("あ" * 200, "x")) == pd.PINTEREST_TITLE_LIMIT


def test_main_pinterest_draft_sends_board_title_url(monkeypatch):
    import notify_buffer as nb
    monkeypatch.setattr(pd, "fetch_image", lambda url: (_jpeg(10, 20), "image/jpeg"))
    monkeypatch.setenv("BUFFER_ACCESS_TOKEN", "t")
    sent = {}
    monkeypatch.setattr(nb, "graphql_request", _fake_buffer(sent))
    assert pd.main(_args("pinterest") + ["--board", "図解"]) == 0
    assert sent["channelId"] == "cp" and sent["saveToDraft"] is True
    assert sent["metadata"]["pinterest"] == {"boardServiceId": "b2", "title": "図解の本文", "url": LINK}
    assert LINK not in sent["text"]


def test_main_pinterest_unknown_board_or_no_channel(monkeypatch):
    import notify_buffer as nb
    monkeypatch.setattr(pd, "fetch_image", lambda url: (_jpeg(10, 20), "image/jpeg"))
    monkeypatch.setenv("BUFFER_ACCESS_TOKEN", "t")
    monkeypatch.setattr(nb, "graphql_request", _fake_buffer({}))
    assert pd.main(_args("pinterest") + ["--board", "無い"]) == 2
    monkeypatch.setattr(nb, "graphql_request", lambda t, q, v: (
        {"data": {"account": {"organizations": [{"id": "o1"}]}}} if "organizations" in q
        else {"data": {"channels": [{"id": "cx", "service": "twitter"}]}}))
    assert pd.main(_args("pinterest")) == 1
