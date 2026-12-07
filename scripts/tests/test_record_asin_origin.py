

def test_demand_pool_does_not_keep_keyword_text():
    """需要枠の語は GSC の検索語由来。public にコミットされる台帳には書かない。"""
    import record_asin_origin as rao
    r = rao.make_record(ts="t", run_id="1", workflow="w", asin="B0AAAAAAAA",
                        pool="demand", source_keyword="ひみつの語")
    assert r["pool"] == "demand" and r["source_keyword"] is None
    r = rao.make_record(ts="t", run_id="1", workflow="w", asin="B0AAAAAAAA",
                        pool="supply-random", source_keyword="積み木")
    assert r["source_keyword"] == "積み木"


def test_experience_in_prompt_is_recorded_only_when_given():
    """#4841 A: 記事レーンがプロンプトに体験談素材を入れたか。渡さない書き手の行には足さない。"""
    import record_asin_origin as rao
    r = rao.make_record(ts="t", run_id="1", workflow="k8-article-writer", asin="B0AAAAAAAA",
                        pool="ranking-sniper", source_keyword=None, experience_in_prompt=True,
                        experience_generated_at="2026-11-14T20:00:00Z")
    assert r["experience_in_prompt"] is True and r["experience_generated_at"] == "2026-11-14T20:00:00Z"
    r = rao.make_record(ts="t", run_id="1", workflow="w", asin="B0AAAAAAAA",
                        pool="ranking-sniper", source_keyword=None)
    assert "experience_in_prompt" not in r and "experience_generated_at" not in r
    r = rao.make_record(ts="t", run_id="1", workflow="w", asin="B0AAAAAAAA",
                        pool="ranking-sniper", source_keyword=None, experience_in_prompt=False)
    assert r["experience_in_prompt"] is False and r["experience_generated_at"] is None
