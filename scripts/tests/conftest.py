"""テスト全体の共通設定。"""
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))


def pytest_configure(config):
    config.addinivalue_line("markers", "listing_review: 商品名の照合の見比べ (listing_review.py) を有効にして回す")


@pytest.fixture(autouse=True)
def _no_listing_review(request, monkeypatch):
    """商品名の照合を「見比べ済み」とみなす。題名・価格などの判定のテストが、本物の台帳
    (data/listing_checks.json) に左右されないようにする。見比べそのもののテストは
    ``@pytest.mark.listing_review`` を付けて外す。"""
    if request.node.get_closest_marker("listing_review"):
        return
    import market_prices
    monkeypatch.setattr(market_prices, "is_unreviewed_text_match", lambda matched: False)


@pytest.fixture(autouse=True)
def _no_decision_key(monkeypatch):
    """手元に Gemini Decision の鍵があっても、テストから本物の API を呼ばない
    (same_product_guard と listing_review の 1 段目は、鍵が無いと聞かずに進む)。"""
    for name in ("GEMINI_API_KEY", "SAME_PRODUCT_DECISION_KEY_FILE"):
        monkeypatch.delenv(name, raising=False)
