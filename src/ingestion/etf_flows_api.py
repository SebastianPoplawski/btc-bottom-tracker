"""
etf_flows_api.py — krok 26
==========================
Przepływy netto amerykańskich spot ETF na BTC (suma 7 dni) z SoSoValue OpenAPI.
Zastępuje cotygodniowy ręczny wpis `etf_flows_usd_7d` w arkuszu.

Źródło: GET https://openapi.sosovalue.com/openapi/v1/etfs/summary-history
        ?symbol=BTC&country_code=US&limit=N
  nagłówek `x-soso-api-key` (klucz z https://sosovalue.com/developer/dashboard →
  „Apply your Key"; limit wg dokumentacji: 100 tys. zapytań / mies., 20 / min).
  Odpowiedź: lista dni {date, total_net_inflow (USD, ujemne = odpływ), ...};
  API udostępnia tylko ostatni miesiąc — wystarcza na sumę 7-dniową.

Definicja pola: `etf_flows_usd_7d` = suma `total_net_inflow` z dni sesyjnych
w oknie 7 dni kalendarzowych kończącym się na OSTATNIM dostępnym dniu
(weekend/święto nie mają wiersza — to nie dziura w danych).

Klucz: st.secrets["SOSOVALUE_API_KEY"] / env. **Bez klucza łagodna degradacja**
(pole puste + warning) — wtedy działa fallback z arkusza, jak dotąd.
Moduł tylko DOSTARCZA wartość; warunek risk-off (`< 0`) liczy config (side=macro).
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Optional

import requests
from tenacity import (
    retry, stop_after_attempt, wait_exponential, retry_if_exception_type,
)

logger = logging.getLogger(__name__)

SOSO_URL = "https://openapi.sosovalue.com/openapi/v1/etfs/summary-history"
HTTP_TIMEOUT = 20
WINDOW_DAYS = 7
FETCH_LIMIT = 20               # ~4 tygodnie sesji — zapas na święta
_USER_AGENT = "btc-bottom-tracker/0.3 (ingestion)"
KEY_NAME = "SOSOVALUE_API_KEY"


def _maybe_cache(ttl_seconds: int):
    """st.cache_data gdy w Streamlit; poza nim no-op (spójnie z fred_api)."""
    try:
        import streamlit as st  # noqa: WPS433
        return st.cache_data(ttl=ttl_seconds, show_spinner=False)
    except Exception:
        def _identity(func):
            return func
        return _identity


def get_api_key() -> Optional[str]:
    """Klucz SoSoValue: najpierw st.secrets, potem env. None gdy brak (bez wyjątku)."""
    try:
        import streamlit as st  # noqa: WPS433
        key = st.secrets.get(KEY_NAME)
        if key:
            return str(key)
    except Exception:
        pass
    return os.environ.get(KEY_NAME) or None


@retry(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=1, max=8),
    retry=retry_if_exception_type(requests.RequestException),
    reraise=True,
)
def _get_json(url: str, params: dict, api_key: str):
    resp = requests.get(url, params=params, timeout=HTTP_TIMEOUT,
                        headers={"User-Agent": _USER_AGENT, "x-soso-api-key": api_key})
    resp.raise_for_status()
    return resp.json()


# --------------------------------------------------------------------------- #
# Czysta logika (testowalna bez sieci)
# --------------------------------------------------------------------------- #
def _records(payload: Any) -> list:
    """Dokumentacja pokazuje gołą listę; tolerujemy też opakowanie {data: [...]}
    (także {data: {list: [...]}}) — format bywał zmieniany między wersjami API."""
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        data = payload.get("data")
        if isinstance(data, list):
            return data
        if isinstance(data, dict) and isinstance(data.get("list"), list):
            return data["list"]
    return []


def parse_flows(payload: Any) -> list[tuple[date, float]]:
    """Odpowiedź API -> [(dzień, przepływ netto USD)] rosnąco; pomija śmieci/braki."""
    out: dict[date, float] = {}
    for r in _records(payload):
        try:
            d = date.fromisoformat(str(r["date"])[:10])
            v = float(r["total_net_inflow"])
        except (KeyError, TypeError, ValueError):
            continue
        if v != v:  # NaN
            continue
        out[d] = v
    return sorted(out.items())


def sum_window(flows: list[tuple[date, float]],
               days: int = WINDOW_DAYS) -> tuple[Optional[float], Optional[date], int]:
    """Suma z okna `days` dni kalendarzowych kończącego się na ostatnim dniu.
    Zwraca (suma, ostatni dzień, liczba sesji w oknie)."""
    if not flows:
        return None, None, 0
    last = flows[-1][0]
    start = last - timedelta(days=days - 1)
    vals = [v for d, v in flows if start <= d <= last]
    return sum(vals), last, len(vals)


# --------------------------------------------------------------------------- #
# Pobranie
# --------------------------------------------------------------------------- #
@_maybe_cache(ttl_seconds=3 * 3600)
def fetch_flows(api_key: Optional[str] = None) -> list[tuple[date, float]]:
    key = api_key or get_api_key()
    if not key:
        raise RuntimeError(f"Brak {KEY_NAME} (st.secrets lub env).")
    payload = _get_json(SOSO_URL, {"symbol": "BTC", "country_code": "US",
                                   "limit": FETCH_LIMIT}, key)
    return parse_flows(payload)


@dataclass
class EtfFlows:
    etf_flows_usd_7d: Optional[float] = None
    as_of: Optional[date] = None
    sessions: int = 0
    warnings: list[str] = field(default_factory=list)


def get_etf_flows() -> EtfFlows:
    """Suma 7-dniowa przepływów spot ETF BTC (US). Błąd = warning, nigdy wyjątek."""
    out = EtfFlows()
    if not get_api_key():
        out.warnings.append(
            f"Brak {KEY_NAME} — przepływy ETF z arkusza (wpis ręczny). Klucz: "
            "https://sosovalue.com/developer/dashboard"
        )
        return out
    try:
        flows = fetch_flows()
    except Exception as exc:
        out.warnings.append(f"SoSoValue niedostępne ({exc}) — przepływy ETF z arkusza.")
        return out
    total, last, n = sum_window(flows)
    if total is None or n == 0:
        out.warnings.append("SoSoValue: brak danych o przepływach ETF — wartość z arkusza.")
        return out
    out.etf_flows_usd_7d, out.as_of, out.sessions = total, last, n
    return out


if __name__ == "__main__":
    import sys
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    logging.basicConfig(level=logging.INFO)
    e = get_etf_flows()
    print(f"as_of={e.as_of}  sessions={e.sessions}  etf_flows_usd_7d={e.etf_flows_usd_7d}")
    for w in e.warnings:
        print("  !", w)
