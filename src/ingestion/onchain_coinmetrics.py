"""
onchain_coinmetrics.py — krok 24
================================
MVRV Z-Score i NUPL liczone AUTOMATYCZNIE z darmowego Coin Metrics Community API
(bez klucza). Zastępują cotygodniowy ręczny odczyt z charts.bitbo.io.

Źródło: https://community-api.coinmetrics.io/v4/timeseries/asset-metrics
  - `CapMrktCurUSD` — kapitalizacja rynkowa (USD), dzienna,
  - `CapMVRVCur`    — MVRV = market cap / realized cap.
Licencja danych: CC BY-NC 4.0 (użytek niekomercyjny, wymagane przypisanie
„Coin Metrics" — podpis jest w UI). Limit: 10 zapytań / 6 s na IP.

Wzory (klasyczne, jak lookintobitcoin / bitbo — pod nie skalibrowany próg Z < 0):
  realized cap = market cap / MVRV
  NUPL         = (market cap − realized cap) / market cap  = 1 − 1/MVRV
  MVRV Z       = (market cap − realized cap) / std(market cap)
                 std = odchylenie standardowe CAŁEJ historii market cap
                 (od pierwszej obserwacji do dnia odczytu, populacyjne).
UWAGA: MVRV Z z CryptoQuant ma INNY wzór (standaryzuje samo MVRV) — nie mieszać.

Coin Metrics publikuje dzień z ~1-dniowym opóźnieniem — odczyt ma własne `as_of`
(ostatnia dostępna obserwacja), zwykle wczoraj.

Moduł tylko DOSTARCZA wartości; progi liczy warstwa sygnałów (config_thresholds).
Zależności: requests, tenacity.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from datetime import date
from typing import Iterable, Optional

import requests
from tenacity import (
    retry, stop_after_attempt, wait_exponential, retry_if_exception_type,
)

logger = logging.getLogger(__name__)

CM_URL = "https://community-api.coinmetrics.io/v4/timeseries/asset-metrics"
CM_START = "2010-07-18"        # pierwsza obserwacja ceny BTC w Coin Metrics
HTTP_TIMEOUT = 30
PAGE_SIZE = 10000              # cała historia dzienna (~6 tys. dni) w 1 zapytaniu
_MAX_PAGES = 5                 # bezpiecznik paginacji
_USER_AGENT = "btc-bottom-tracker/0.3 (ingestion)"
METRICS = ("CapMrktCurUSD", "CapMVRVCur")
ATTRIBUTION = "MVRV Z i NUPL: dane Coin Metrics (CC BY-NC 4.0)."

# Bezpiecznik jakości: Z-score potrzebuje długiej historii, inaczej std jest
# niemiarodajne (np. gdy API zwróci tylko ogon serii).
MIN_HISTORY_DAYS = 1000


def _maybe_cache(ttl_seconds: int):
    """st.cache_data gdy w Streamlit; poza nim no-op (spójnie z fred_api)."""
    try:
        import streamlit as st  # noqa: WPS433
        return st.cache_data(ttl=ttl_seconds, show_spinner=False)
    except Exception:
        def _identity(func):
            return func
        return _identity


@retry(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=1, max=8),
    retry=retry_if_exception_type(requests.RequestException),
    reraise=True,
)
def _get_json(url: str, params: Optional[dict] = None):
    resp = requests.get(url, params=params, timeout=HTTP_TIMEOUT,
                        headers={"User-Agent": _USER_AGENT})
    resp.raise_for_status()
    return resp.json()


# --------------------------------------------------------------------------- #
# Czysta logika (testowalna bez sieci)
# --------------------------------------------------------------------------- #
def parse_rows(rows: Iterable[dict]) -> list[tuple[date, float, float]]:
    """Wiersze API -> [(dzień, market_cap, mvrv)] rosnąco po dacie.
    Pomija wiersze z brakami/śmieciami i nie-dodatnimi wartościami."""
    out: dict[date, tuple[float, float]] = {}
    for r in rows or []:
        try:
            d = date.fromisoformat(str(r["time"])[:10])
            mc = float(r["CapMrktCurUSD"])
            mvrv = float(r["CapMVRVCur"])
        except (KeyError, TypeError, ValueError):
            continue
        if not (mc > 0 and mvrv > 0) or math.isinf(mc) or math.isinf(mvrv):
            continue
        out[d] = (mc, mvrv)
    return [(d, mc, mv) for d, (mc, mv) in sorted(out.items())]


def nupl_from_mvrv(mvrv: float) -> Optional[float]:
    """NUPL = 1 − 1/MVRV (algebraicznie = (MC − RC)/MC)."""
    if mvrv is None or mvrv <= 0:
        return None
    return 1.0 - 1.0 / mvrv


def _pstdev(values: list[float]) -> float:
    n = len(values)
    mean = sum(values) / n
    return math.sqrt(sum((v - mean) ** 2 for v in values) / n)


def mvrv_z_on(series: list[tuple[date, float, float]],
              target: Optional[date] = None) -> tuple[Optional[float], Optional[date]]:
    """MVRV Z na dzień `target` (ostatnia obserwacja <= target; None = ostatnia).
    std liczone z market cap od początku historii DO tego dnia (bez zaglądania
    w przyszłość — ten sam wynik dziś i w backfillu). Zwraca (z, as_of)."""
    hist = [row for row in series if target is None or row[0] <= target]
    if len(hist) < MIN_HISTORY_DAYS:
        return None, (hist[-1][0] if hist else None)
    d, mc, mvrv = hist[-1]
    sd = _pstdev([row[1] for row in hist])
    if sd <= 0:
        return None, d
    realized = mc / mvrv
    return (mc - realized) / sd, d


# --------------------------------------------------------------------------- #
# Pobranie
# --------------------------------------------------------------------------- #
@_maybe_cache(ttl_seconds=6 * 3600)
def fetch_history() -> list[tuple[date, float, float]]:
    """Cała dzienna historia market cap + MVRV dla BTC (z paginacją)."""
    params: Optional[dict] = {
        "assets": "btc",
        "metrics": ",".join(METRICS),
        "frequency": "1d",
        "start_time": CM_START,
        "page_size": PAGE_SIZE,
    }
    url = CM_URL
    rows: list[dict] = []
    for _ in range(_MAX_PAGES):
        payload = _get_json(url, params) or {}
        rows.extend(payload.get("data") or [])
        nxt = payload.get("next_page_url")
        if not nxt:
            break
        url, params = nxt, None      # next_page_url ma już komplet parametrów
    return parse_rows(rows)


@dataclass
class OnchainData:
    mvrv_z_score: Optional[float] = None
    nupl: Optional[float] = None
    as_of: Optional[date] = None
    warnings: list[str] = field(default_factory=list)


def get_onchain() -> OnchainData:
    """MVRV Z + NUPL na ostatni dostępny dzień. Błąd = warning (nigdy wyjątek)."""
    out = OnchainData()
    try:
        series = fetch_history()
    except Exception as exc:
        out.warnings.append(f"Coin Metrics niedostępne ({exc}) — MVRV Z/NUPL z arkusza.")
        return out
    if not series:
        out.warnings.append("Coin Metrics: pusta odpowiedź — MVRV Z/NUPL z arkusza.")
        return out
    out.nupl = nupl_from_mvrv(series[-1][2])
    out.mvrv_z_score, out.as_of = mvrv_z_on(series)
    if out.mvrv_z_score is None:
        out.warnings.append(
            f"Coin Metrics: za krótka historia ({len(series)} dni) do MVRV Z — "
            "MVRV Z z arkusza."
        )
    return out


if __name__ == "__main__":
    import sys
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    logging.basicConfig(level=logging.INFO)
    o = get_onchain()
    print(f"as_of={o.as_of}  mvrv_z_score={o.mvrv_z_score}  nupl={o.nupl}")
    for w in o.warnings:
        print("  !", w)
