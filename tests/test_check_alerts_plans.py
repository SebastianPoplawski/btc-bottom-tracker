"""
test_check_alerts_plans.py — krok 27
check_alerts czyta plany transz z arkusza (jak dashboard), BigQuery = fallback.
Bez sieci: moduły sheets / bigquery_client podmienione.
"""
from __future__ import annotations

import os
import sys
import types

import pandas as pd

_root = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(_root, "scripts"))
import check_alerts as ca  # noqa: E402

_DCA = pd.DataFrame([{"tranche_id": 1, "trigger_price_usd": 70000, "status": "pending"}])
_SELL = pd.DataFrame([{"tranche_id": 1, "trigger_price_usd": 150000, "status": "pending"}])


def _fake_sheets(monkeypatch, dca=_DCA, sell=_SELL, fail=False):
    mod = types.ModuleType("sheets")

    def open_book():
        if fail:
            raise RuntimeError("gspread down")
        return object()
    mod.open_book = open_book
    mod.read_dca = lambda book: (dca, None)
    mod.read_sell = lambda book: (sell, None)
    monkeypatch.setitem(sys.modules, "sheets", mod)


def _fake_bq(monkeypatch, dca=None, sell=None, dca_raises=False):
    def read_dca():
        if dca_raises:
            raise RuntimeError("404 dca_tranches_ext")
        return dca
    monkeypatch.setattr(ca.wh, "read_dca_tranches", read_dca)
    monkeypatch.setattr(ca.wh, "read_sell_tranches",
                        lambda: sell if sell is not None else pd.DataFrame())


def test_plans_from_sheet_even_if_bq_table_missing(monkeypatch):
    _fake_sheets(monkeypatch)
    _fake_bq(monkeypatch, dca_raises=True)
    dca, sell = ca._load_plans()
    assert len(dca) == 1 and len(sell) == 1


def test_bq_fallback_when_sheet_down(monkeypatch):
    _fake_sheets(monkeypatch, fail=True)
    _fake_bq(monkeypatch, dca=_DCA, sell=_SELL)
    dca, sell = ca._load_plans()
    assert dca is _DCA and sell is _SELL


def test_empty_everywhere_gives_none(monkeypatch, capsys):
    _fake_sheets(monkeypatch, dca=pd.DataFrame(), sell=pd.DataFrame())
    _fake_bq(monkeypatch, dca_raises=True)
    dca, sell = ca._load_plans()
    assert dca is None and sell is None
    assert "transze DCA poza alertem" in capsys.readouterr().out
