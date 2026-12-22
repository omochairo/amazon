"""認証語の検出: 公式ページの表記の揺れと、「受けていない」という否定 (#4828)。"""
import quality_gate as q


def test_not_tested_is_not_a_claim():
    data = {"claims": [{"claim": "乳幼児対象の食品衛生法検査は受けていない"}], "product": {}}
    assert q._undeclared_cert_claims(data) == {}


def test_maker_page_ce_wording_counts_as_ce():
    for wording in ("安全基準 ヨーロッパ安全基準CE", "CE（ヨーロッパEU諸国共通の安全基準）を取得"):
        assert any(t in wording for t in q._CERT_HTML_TOKENS["CE"]), wording
