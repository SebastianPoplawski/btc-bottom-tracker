"""
test_etf_flows.py — krok 26
Przepływy spot ETF (SoSoValue): parser (lista / opakowanie), suma 7 dni,
degradacja bez klucza/sieci + montaż w run_ingest.collect_values. Bez sieci.
"""
from __future__ import annotations

import os
import sys
from datetime import date

import pytest

_root = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(_root, "src", "ingestion"))
sys.path.insert(0, os.path.join(_root, "src", "warehouse"))
import etf_flows_api as ef  # noqa: E402

_DOC_EXAMPLE = [
    {"date": "2024-04-12", "total_net_inflow": "-55066297.0000000000000000",
     "total_value_traded": "1", "total_net_assets": "1", "cum_net_inflow": "1"},
    {"date": "2024-04-11", "total_net_inflow": "91269283.0000000000000000"},
]


def test_parse_bare_list_from_docs():
    out = ef.parse_flows(_DOC_EXAMPLE)
    assert out == [(date(2024, 4, 11), 91269283.0), (date(2024, 4, 12), -55066297.0)]


@pytest.mark.parametrize("payload", [
    {"code": 0, "data": _DOC_EXAMPLE},
    {"code": 0, "data": {"list": _DOC_EXAMPLE}},
])
def test_parse_wrapped(payload):
    assert len(ef.parse_flows(payload)) == 2


def test_parse_garbage():
    assert ef.parse_flows(None) == []
    assert ef.parse_flows({"data": "x"}) == []
    assert ef.parse_flows([{"date": "zle", "total_net_inflow": "1"},
                           {"date": "2024-01-01"},
                           {"date": "2024-01-02", "total_net_inflow": "nan"}]) == []


def test_sum_window_seven_calendar_days():
    flows = [(date(2026, 11, 26), 999.0),     # poza oknem
             (date(2026, 11, 28), 100.0),     # pt — pierwszy dzień okna (4.12 − 6)
             (date(2026, 12, 1), -50.0),
             (date(2026, 12, 2), -30.0),
             (date(2026, 12, 4), 10.0)]       # ostatni dzień
    total, last, n = ef.sum_window(flows)
    assert (total, last, n) == (30.0, date(2026, 12, 4), 4)
    assert ef.sum_window([]) == (None, None, 0)


def test_get_etf_flows_without_key(monkeypatch):
    monkeypatch.setattr(ef, "get_api_key", lambda: None)
    out = ef.get_etf_flows()
    assert out.etf_flows_usd_7d is None
    assert any("Brak SOSOVALUE_API_KEY" in w for w in out.warnings)


def test_get_etf_flows_ok(monkeypatch):
    monkeypatch.setattr(ef, "get_api_key", lambda: "k")
    monkeypatch.setattr(ef, "fetch_flows", lambda: ef.parse_flows(_DOC_EXAMPLE))
    out = ef.get_etf_flows()
    assert out.etf_flows_usd_7d == pytest.approx(36203014.0)
    assert out.as_of == date(2024, 4, 12) and out.sessions == 2 and out.warnings == []


def test_get_etf_flows_network_failure(monkeypatch):
    monkeypatch.setattr(ef, "get_api_key", lambda: "k")

    def boom():
        raise RuntimeError("401")
    monkeypatch.setattr(ef, "fetch_flows", boom)
    out = ef.get_etf_flows()
    assert out.etf_flows_usd_7d is None
    assert any("SoSoValue niedostępne" in w for w in out.warnings)


def test_fetch_sends_key_header(monkeypatch):
    seen = {}

    def fake_get(url, params, api_key):
        seen.update(url=url, params=params, key=api_key)
        return _DOC_EXAMPLE
    monkeypatch.setattr(ef, "_get_json", fake_get)
    assert len(ef.fetch_flows(api_key="abc")) == 2
    assert seen["key"] == "abc"
    assert seen["params"]["symbol"] == "BTC" and seen["params"]["country_code"] == "US"


# --------------------------------------------------------------------------- #
# run_ingest: auto wygrywa, arkusz = fallback
# --------------------------------------------------------------------------- #
def _stub_all(monkeypatch, ri, etf, manual):
    import price_binance as pb
    import fred_api as fa
    import onchain_coinmetrics as oc
    monkeypatch.setattr(ri.price_binance, "get_price_and_ma", lambda: pb.PriceData(
        price_usd=None, ma_200w=None, weeks_available=0))
    monkeypatch.setattr(ri.fear_greed_api, "fetch_fear_greed",
                        lambda: type("FG", (), {"value": None, "warnings": []})())
    monkeypatch.setattr(ri.fred_api, "get_macro", lambda: fa.MacroData())
    monkeypatch.setattr(ri.onchain_coinmetrics, "get_onchain", lambda: oc.OnchainData())
    monkeypatch.setattr(ri.etf_flows_api, "get_etf_flows", lambda: etf)
    bundle = type("B", (), {"validation": type("V", (), {"warnings": []})(),
                            "readings": None})()
    monkeypatch.setattr(ri.sheets, "load_all", lambda: bundle)
    monkeypatch.setattr(ri.sheets, "latest_reading", lambda df: {"x": 1})
    monkeypatch.setattr(ri.sheets, "build_reading_values", lambda row: dict(manual))


def test_collect_values_etf_auto_beats_sheet(monkeypatch):
    import run_ingest as ri
    _stub_all(monkeypatch, ri, ef.EtfFlows(etf_flows_usd_7d=-230000000.456),
              {"etf_flows_usd_7d": 5.0})
    values, _ = ri.collect_values(date(2026, 12, 6))
    assert values["etf_flows_usd_7d"] == pytest.approx(-230000000.46)


def test_collect_values_etf_sheet_fallback(monkeypatch):
    import run_ingest as ri
    _stub_all(monkeypatch, ri, ef.EtfFlows(warnings=["Brak SOSOVALUE_API_KEY"]),
              {"etf_flows_usd_7d": -1.5e8})
    values, warnings = ri.collect_values(date(2026, 12, 6))
    assert values["etf_flows_usd_7d"] == -1.5e8
    assert "Brak SOSOVALUE_API_KEY" in warnings
