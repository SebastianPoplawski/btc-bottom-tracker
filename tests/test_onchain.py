"""
test_onchain.py — krok 24
MVRV Z i NUPL z Coin Metrics: parser, wzory, std bez zaglądania w przyszłość,
paginacja, łagodna degradacja + montaż w run_ingest.collect_values. Bez sieci.
Uruchom z korzenia repo:  python -m pytest tests/ -q
"""
from __future__ import annotations

import math
import os
import sys
from datetime import date, timedelta

import pytest

_root = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(_root, "src", "ingestion"))
sys.path.insert(0, os.path.join(_root, "src", "warehouse"))
import onchain_coinmetrics as oc  # noqa: E402


def _rows(n, start=date(2015, 1, 1), mc=lambda i: 1e9 * (1 + i), mvrv=lambda i: 2.0):
    return [{"asset": "btc", "time": f"{start + timedelta(days=i)}T00:00:00.000000000Z",
             "CapMrktCurUSD": str(mc(i)), "CapMVRVCur": str(mvrv(i))} for i in range(n)]


# --------------------------------------------------------------------------- #
# Parser
# --------------------------------------------------------------------------- #
def test_parse_rows_sorts_and_skips_garbage():
    rows = [
        {"time": "2026-12-05T00:00:00Z", "CapMrktCurUSD": "861917021828.38", "CapMVRVCur": "0.8269"},
        {"time": "2026-12-03T00:00:00Z", "CapMrktCurUSD": "1066092707198.1", "CapMVRVCur": "1.0106"},
        {"time": "2026-12-04T00:00:00Z", "CapMVRVCur": "0.86"},                 # brak MC
        {"time": "zepsuta", "CapMrktCurUSD": "1", "CapMVRVCur": "1"},
        {"time": "2026-12-06T00:00:00Z", "CapMrktCurUSD": "0", "CapMVRVCur": "1"},  # MC<=0
    ]
    out = oc.parse_rows(rows)
    assert [d for d, _, _ in out] == [date(2026, 12, 3), date(2026, 12, 5)]
    assert out[-1][2] == pytest.approx(0.8269)


def test_parse_rows_empty():
    assert oc.parse_rows([]) == []
    assert oc.parse_rows(None) == []


# --------------------------------------------------------------------------- #
# Wzory
# --------------------------------------------------------------------------- #
def test_nupl_from_mvrv():
    assert oc.nupl_from_mvrv(1.0) == pytest.approx(0.0)
    assert oc.nupl_from_mvrv(2.0) == pytest.approx(0.5)
    # odczyt 2026-12-05 z Coin Metrics: MVRV 0.827 -> NUPL ~ -0.209
    # (bitbo pokazywał -0.20 na 2026-12-06 — zgodne)
    assert oc.nupl_from_mvrv(0.826955) == pytest.approx(-0.2093, abs=1e-3)
    assert oc.nupl_from_mvrv(0) is None


def test_mvrv_z_matches_manual_formula():
    series = oc.parse_rows(_rows(1500))
    z, as_of = oc.mvrv_z_on(series)
    mcs = [mc for _, mc, _ in series]
    mean = sum(mcs) / len(mcs)
    sd = math.sqrt(sum((v - mean) ** 2 for v in mcs) / len(mcs))
    mc, mvrv = series[-1][1], series[-1][2]
    assert z == pytest.approx((mc - mc / mvrv) / sd)
    assert as_of == series[-1][0]


def test_mvrv_z_sign_follows_mvrv():
    below = oc.parse_rows(_rows(1500, mvrv=lambda i: 0.8))
    above = oc.parse_rows(_rows(1500, mvrv=lambda i: 3.0))
    assert oc.mvrv_z_on(below)[0] < 0 < oc.mvrv_z_on(above)[0]


def test_mvrv_z_no_lookahead_for_past_target():
    """Z na dzień w przeszłości liczy std tylko z historii do tego dnia."""
    series = oc.parse_rows(_rows(2000))
    target = series[1499][0]
    z_past, as_of = oc.mvrv_z_on(series, target)
    z_trunc, _ = oc.mvrv_z_on(series[:1500])
    assert as_of == target
    assert z_past == pytest.approx(z_trunc)


def test_mvrv_z_needs_long_history():
    series = oc.parse_rows(_rows(oc.MIN_HISTORY_DAYS - 1))
    z, as_of = oc.mvrv_z_on(series)
    assert z is None and as_of == series[-1][0]
    assert oc.mvrv_z_on([]) == (None, None)


# --------------------------------------------------------------------------- #
# Pobranie: paginacja + degradacja
# --------------------------------------------------------------------------- #
def test_fetch_history_follows_pagination(monkeypatch):
    pages = {
        oc.CM_URL: {"data": _rows(2), "next_page_url": "https://x/next"},
        "https://x/next": {"data": _rows(1, start=date(2015, 1, 3))},
    }
    calls = []

    def fake_get(url, params=None):
        calls.append((url, params))
        return pages[url]
    monkeypatch.setattr(oc, "_get_json", fake_get)
    out = oc.fetch_history()
    assert len(out) == 3
    assert calls[0][1]["metrics"] == "CapMrktCurUSD,CapMVRVCur"
    assert calls[1] == ("https://x/next", None)


def test_get_onchain_ok(monkeypatch):
    monkeypatch.setattr(oc, "fetch_history", lambda: oc.parse_rows(_rows(1500, mvrv=lambda i: 0.8)))
    o = oc.get_onchain()
    assert o.nupl == pytest.approx(-0.25)
    assert o.mvrv_z_score is not None and o.mvrv_z_score < 0
    assert o.as_of == date(2015, 1, 1) + timedelta(days=1499)
    assert o.warnings == []


def test_get_onchain_network_failure_is_warning(monkeypatch):
    def boom():
        raise RuntimeError("403")
    monkeypatch.setattr(oc, "fetch_history", boom)
    o = oc.get_onchain()
    assert o.mvrv_z_score is None and o.nupl is None
    assert any("Coin Metrics niedostępne" in w for w in o.warnings)


def test_get_onchain_short_history_keeps_nupl(monkeypatch):
    monkeypatch.setattr(oc, "fetch_history", lambda: oc.parse_rows(_rows(10)))
    o = oc.get_onchain()
    assert o.mvrv_z_score is None
    assert o.nupl == pytest.approx(0.5)
    assert any("za krótka historia" in w for w in o.warnings)


# --------------------------------------------------------------------------- #
# run_ingest: auto wygrywa, arkusz = fallback
# --------------------------------------------------------------------------- #
def _stub_sources(monkeypatch, ri):
    import price_binance as pb
    import fred_api as fa
    monkeypatch.setattr(ri.price_binance, "get_price_and_ma", lambda: pb.PriceData(
        price_usd=None, ma_200w=None, weeks_available=0))
    monkeypatch.setattr(ri.fear_greed_api, "fetch_fear_greed",
                        lambda: type("FG", (), {"value": None, "warnings": []})())
    monkeypatch.setattr(ri.fred_api, "get_macro", lambda: fa.MacroData())
    monkeypatch.setattr(ri.etf_flows_api, "get_etf_flows", lambda: ri.etf_flows_api.EtfFlows())


def _stub_sheet(monkeypatch, ri, manual: dict):
    bundle = type("B", (), {"validation": type("V", (), {"warnings": []})(),
                            "readings": None})()
    monkeypatch.setattr(ri.sheets, "load_all", lambda: bundle)
    monkeypatch.setattr(ri.sheets, "latest_reading", lambda df: {"x": 1})
    monkeypatch.setattr(ri.sheets, "build_reading_values", lambda row: dict(manual))


def test_collect_values_auto_onchain_beats_sheet(monkeypatch):
    import run_ingest as ri
    _stub_sources(monkeypatch, ri)
    monkeypatch.setattr(ri.onchain_coinmetrics, "get_onchain", lambda: oc.OnchainData(
        mvrv_z_score=-0.271234, nupl=-0.209321, as_of=date(2026, 12, 5)))
    _stub_sheet(monkeypatch, ri, {"mvrv_z_score": 0.34, "nupl": 0.12,
                                  "whale_accumulating": True})
    values, _ = ri.collect_values(date(2026, 12, 6))
    assert values["mvrv_z_score"] == pytest.approx(-0.2712)
    assert values["nupl"] == pytest.approx(-0.2093)
    assert values["whale_accumulating"] is True        # ręczne pole bez zmian


def test_collect_values_sheet_fallback_when_onchain_down(monkeypatch):
    import run_ingest as ri
    _stub_sources(monkeypatch, ri)
    monkeypatch.setattr(ri.onchain_coinmetrics, "get_onchain",
                        lambda: oc.OnchainData(warnings=["Coin Metrics niedostępne (x)"]))
    _stub_sheet(monkeypatch, ri, {"mvrv_z_score": -0.27, "nupl": -0.20})
    values, warnings = ri.collect_values(date(2026, 12, 6))
    assert values["mvrv_z_score"] == -0.27 and values["nupl"] == -0.20
    assert any("Coin Metrics" in w for w in warnings)
