"""public の Actions ログに検索語・volume を出さない (既定ログは件数だけ)。"""
import json
import logging
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import probe_demand_supply as pds  # noqa: E402
import probe_ubersuggest_products as pup  # noqa: E402

SECRET = "ひみつの検索語"


def test_probe_demand_supply_dry_run_hides_keyword_by_default(tmp_path, caplog):
    kw = tmp_path / "kw.json"
    kw.write_text(json.dumps({"keywords": [{"keyword": SECRET}]}), encoding="utf-8")
    arts = tmp_path / "arts"
    arts.mkdir()
    with caplog.at_level(logging.INFO):
        pds.run(kw, arts, tmp_path / "o.json", 0, "All", 10, True)
    assert SECRET not in caplog.text
    caplog.clear()
    with caplog.at_level(logging.INFO):
        pds.run(kw, arts, tmp_path / "o.json", 0, "All", 10, True, verbose=True)
    assert SECRET in caplog.text


def test_probe_ubersuggest_dry_run_hides_query_by_default(tmp_path, caplog):
    d = tmp_path / "d.json"
    d.write_text(json.dumps({"keywords": [{"query": SECRET, "raw_query": SECRET,
                                           "volume": 12345, "sites": ["example.com"]}]}),
                 encoding="utf-8")
    with caplog.at_level(logging.INFO):
        pup.run(d, tmp_path / "o.json", 0, "All", 10, True)
    assert SECRET not in caplog.text and "12345" not in caplog.text
    caplog.clear()
    with caplog.at_level(logging.INFO):
        pup.run(d, tmp_path / "o.json", 0, "All", 10, True, verbose=True)
    assert SECRET in caplog.text
