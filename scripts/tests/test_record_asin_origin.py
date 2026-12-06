

def test_demand_pool_does_not_keep_keyword_text():
    """需要枠の語は GSC の検索語由来。public にコミットされる台帳には書かない。"""
    import record_asin_origin as rao
    r = rao.make_record(ts="t", run_id="1", workflow="w", asin="B0AAAAAAAA",
                        pool="demand", source_keyword="ひみつの語")
    assert r["pool"] == "demand" and r["source_keyword"] is None
    r = rao.make_record(ts="t", run_id="1", workflow="w", asin="B0AAAAAAAA",
                        pool="supply-random", source_keyword="積み木")
    assert r["source_keyword"] == "積み木"
