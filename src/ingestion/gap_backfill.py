"""
gap_backfill.py — krok 22 (uzupelnianie luk w historii)
=======================================================
Gdy cron ingestu stoi (np. GitHub wylaczyl zaplanowany workflow po 60 dniach
bez aktywnosci w repo), w `indicator_readings` powstaje dziura i wykresy sie
urywaja. Ten modul odtwarza brakujace dni z danych HISTORYCZNYCH tych samych
zrodel, z ktorych korzysta cron:

  - price_usd           -> dzienne zamkniecie (Binance; fallback Kraken),
  - ma_200w             -> srednia 200 tygodniowych zamkniec znanych na koniec dnia,
  - ma_111d / ma_350d   -> srednie dziennych zamkniec do danego dnia wlacznie,
  - fear_greed          -> historia alternative.me,
  - makro (FRED)        -> ostatnia obserwacja z data <= dany dzien.

Czego CELOWO nie uzupelniamy: wskaznikow recznych (mvrv_z_score, nupl,
whale_*, etf_flows_usd_7d). Nikt ich w tych dniach nie odczytal, wiec zostaja
puste — przeniesienie starej wartosci udawaloby dane, ktorych nie ma.

Roznice wzgledem wiersza z crona (swiadome, opisane w `notes` kazdego wiersza):
  - cena to ZAMKNIECIE dnia (00:00 UTC nastepnego dnia), a nie spot z godziny crona,
  - makro jest dobierane po dacie OBSERWACJI, nie publikacji — miesieczne M2
    moze byc "znane" kilka tygodni wczesniej, niz faktycznie je opublikowano.

Zapis: `insert_reading_if_absent` — wstawia TYLKO dni, ktorych w tabeli nie ma.
Istniejacych wierszy nie da sie tym nadpisac; powtorne uruchomienie jest bezpieczne.

Uruchomienie: scripts/backfill_gap.py (lokalnie) albo workflow `backfill-gap`.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Optional

# Importy dzialaja i jako pakiet, i przy bezposrednim uruchomieniu skryptu.
try:
    from . import price_binance, fear_greed_api, fred_api
    from ..warehouse import bigquery_client as wh
except ImportError:
    import os
    import sys
    _here = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, _here)                                   # src/ingestion
    sys.path.insert(0, os.path.join(_here, "..", "warehouse"))  # src/warehouse
    import price_binance          # type: ignore
    import fear_greed_api         # type: ignore
    import fred_api               # type: ignore
    import bigquery_client as wh  # type: ignore

logger = logging.getLogger(__name__)

Closes = list[tuple[date, float]]

DEFAULT_LOOKBACK_DAYS = 60     # domyslny zakres: ostatnie 60 dni do wczoraj
MAX_RANGE_DAYS = 365           # bezpiecznik: Kraken oddaje ~720 dziennych swiec
BINANCE_DAILY_LIMIT = 1000     # maks. klines Binance — zapas na 350DMA dla starszych dni
BINANCE_WEEKLY_LIMIT = 300     # 200 tygodni + zapas na zakres backfillu
NOTE = ("backfill luki (krok 22): cena = zamkniecie dnia, MA i F&G z historii API; "
        "wskazniki reczne nieuzupelniane")


# --------------------------------------------------------------------------- #
# Czysta logika (testowalna bez sieci)
# --------------------------------------------------------------------------- #
def utc_today() -> date:
    return datetime.now(timezone.utc).date()


def resolve_range(start: Optional[date], end: Optional[date],
                  today: Optional[date] = None) -> tuple[date, date]:
    """Ustala zakres [start, end]. Domyslnie: 60 dni wstecz do WCZORAJ (UTC).

    Dzisiejszego dnia nie uzupelniamy nigdy: jego swieca jeszcze trwa, a wiersz
    na dzis nalezy do crona. Zakres jest przycinany do wczoraj i walidowany."""
    today = today or utc_today()
    yesterday = today - timedelta(days=1)
    end = min(end or yesterday, yesterday)
    start = start or (end - timedelta(days=DEFAULT_LOOKBACK_DAYS))
    if start > end:
        raise ValueError(f"Pusty zakres: start {start} > end {end} (koniec przyciety do wczoraj).")
    if (end - start).days > MAX_RANGE_DAYS:
        raise ValueError(f"Zakres dluzszy niz {MAX_RANGE_DAYS} dni — zawez --start/--end.")
    return start, end


def missing_dates(start: date, end: date, existing: set[date]) -> list[date]:
    """Dni z zakresu [start, end], ktorych nie ma w `existing` (rosnaco)."""
    out: list[date] = []
    day = start
    while day <= end:
        if day not in existing:
            out.append(day)
        day += timedelta(days=1)
    return out


def close_on(closes: Closes, day: date) -> Optional[float]:
    """Zamkniecie dokladnie z dnia `day` (None gdy brak swiecy)."""
    for d, c in closes:
        if d == day:
            return c
    return None


def ma_as_of(closes: Closes, as_of: date, window: int) -> Optional[float]:
    """Srednia z ostatnich `window` zamkniec o dacie <= `as_of`.

    `closes` to [(data_konca_okresu, close)] rosnaco. None, gdy na dany dzien
    znanych jest mniej niz `window` zamkniec — nie liczymy sredniej z niepelnego okna."""
    known = [c for d, c in closes if d <= as_of]
    if len(known) < window:
        return None
    return sum(known[-window:]) / window


def kraken_weekly_to_period_end(closes: Closes) -> Closes:
    """Kraken datuje tygodniowa swiece POCZATKIEM tygodnia; przesuwamy na jego
    ostatni dzien (+6), zeby `ma_as_of` wiedzialo, od kiedy zamkniecie jest znane.
    (Binance datuje swiece czasem zamkniecia, wiec tam korekta nie jest potrzebna.)"""
    return [(d + timedelta(days=6), c) for d, c in closes]


def macro_as_of(series: dict[str, list[tuple[date, float]]], day: date) -> dict[str, float]:
    """Pola makro na dzien `day` z serii FRED przycietych do obserwacji <= day.

    Uzywa tych samych funkcji co cron (fred_api.compute_delta / compute_yoy_pct),
    wiec definicje delt 3M i dynamiki r/r sa identyczne. Brakujace pola pomija."""
    out: dict[str, float] = {}

    def _cut(key: str) -> list[tuple[date, float]]:
        return [(d, v) for d, v in series.get(key, []) if d <= day]

    dff = _cut(fred_api.SERIES_FED_FUNDS)
    if dff:
        out["fed_funds_rate"] = dff[-1][1]
        delta = fred_api.compute_delta(dff, fred_api.DELTA_3M_DAYS)
        if delta is not None:
            out["fed_funds_delta_3m"] = delta

    dxy = _cut(fred_api.SERIES_DOLLAR)
    if dxy:
        out["dxy_proxy"] = dxy[-1][1]
        delta = fred_api.compute_delta(dxy, fred_api.DELTA_3M_DAYS)
        if delta is not None:
            out["dxy_delta_3m"] = delta

    m2 = _cut(fred_api.SERIES_M2)
    if m2:
        yoy = fred_api.compute_yoy_pct(m2)
        if yoy is not None:
            out["m2_yoy"] = yoy
    return out


def build_rows(days: list[date], daily: Closes, weekly_by_end: Closes,
               fng: dict[date, int],
               macro_series: Optional[dict[str, list[tuple[date, float]]]] = None,
               ) -> tuple[dict[date, dict[str, Any]], list[str]]:
    """Buduje wartosci pod zapis dla kazdego brakujacego dnia.

    Dzien bez dziennego zamkniecia jest POMIJANY (z ostrzezeniem): bez ceny wiersz
    bylby pusty na wykresie, a wstawiony blokowalby pozniejsze poprawne uzupelnienie
    (zapis jest insert-only). Pozostale pola sa opcjonalne — brak = NULL."""
    rows: dict[date, dict[str, Any]] = {}
    warnings: list[str] = []
    no_price: list[date] = []
    partial: dict[str, int] = {}

    for day in days:
        price = close_on(daily, day)
        if price is None:
            no_price.append(day)
            continue
        values: dict[str, Any] = {"price_usd": price, "notes": NOTE}

        optional = {
            "ma_200w": ma_as_of(weekly_by_end, day, price_binance.MA_WINDOW),
            "ma_111d": ma_as_of(daily, day, price_binance.MA_111_WINDOW),
            "ma_350d": ma_as_of(daily, day, price_binance.MA_350_WINDOW),
            "fear_greed": fng.get(day),
        }
        for key, val in optional.items():
            if val is None:
                partial[key] = partial.get(key, 0) + 1
            else:
                values[key] = val

        if macro_series:
            values.update(macro_as_of(macro_series, day))
        rows[day] = values

    if no_price:
        warnings.append(
            f"Brak dziennego zamkniecia dla {len(no_price)} dni "
            f"({no_price[0]}..{no_price[-1]}) — pominiete, nic nie wstawiono."
        )
    for key, count in sorted(partial.items()):
        warnings.append(f"'{key}' niedostepne dla {count} z {len(rows)} dni — zostaje puste.")
    return rows, warnings


# --------------------------------------------------------------------------- #
# Pobieranie zrodel (siec) — kazde zrodlo degraduje sie do ostrzezenia
# --------------------------------------------------------------------------- #
def fetch_daily() -> tuple[Closes, list[str]]:
    """Dzienne zamkniecia [(dzien, close)]: Binance (pelny limit) -> Kraken."""
    warnings: list[str] = []
    try:
        return price_binance.fetch_daily_closes_binance(limit=BINANCE_DAILY_LIMIT), warnings
    except Exception as exc:
        warnings.append(f"Binance klines 1d niedostepne ({exc}); fallback na Kraken.")
    try:
        return price_binance.fetch_daily_closes_kraken(), warnings
    except Exception as exc:
        warnings.append(f"Kraken klines 1d niedostepne ({exc}) — brak cen do backfillu.")
        return [], warnings


def fetch_weekly_by_end() -> tuple[Closes, list[str]]:
    """Tygodniowe zamkniecia datowane KONCEM tygodnia: Binance -> Kraken (+6 dni)."""
    warnings: list[str] = []
    try:
        return price_binance.fetch_weekly_closes_binance(limit=BINANCE_WEEKLY_LIMIT), warnings
    except Exception as exc:
        warnings.append(f"Binance klines 1w niedostepne ({exc}); fallback na Kraken.")
    try:
        return kraken_weekly_to_period_end(price_binance.fetch_weekly_closes_kraken()), warnings
    except Exception as exc:
        warnings.append(f"Kraken klines 1w niedostepne ({exc}) — ma_200w zostaje puste.")
        return [], warnings


def fetch_macro_series(start: date, today: Optional[date] = None,
                       ) -> tuple[dict[str, list[tuple[date, float]]], list[str]]:
    """Serie FRED siegajace wystarczajaco daleko przed `start`, by policzyc delty
    3M i dynamike r/r dla najstarszego uzupelnianego dnia. Brak klucza = ostrzezenie."""
    warnings: list[str] = []
    out: dict[str, list[tuple[date, float]]] = {}
    if not fred_api.get_api_key():
        warnings.append("Brak FRED_API_KEY — pola makro w uzupelnianych dniach zostaja puste.")
        return out, warnings

    today = today or utc_today()
    span = (today - start).days
    margin = fred_api._LOOKBACK_MARGIN
    plan = (
        (fred_api.SERIES_FED_FUNDS, span + fred_api.DELTA_3M_DAYS + margin),
        (fred_api.SERIES_DOLLAR, span + fred_api.DELTA_3M_DAYS + margin),
        (fred_api.SERIES_M2, span + fred_api.M2_YOY_DAYS + 2 * margin),
    )
    for series_id, days_back in plan:
        try:
            out[series_id] = fred_api.fetch_series(series_id, days_back)
        except Exception as exc:
            warnings.append(f"FRED {series_id} niedostepne ({exc}).")
    return out, warnings


# --------------------------------------------------------------------------- #
# Orkiestracja
# --------------------------------------------------------------------------- #
@dataclass
class GapResult:
    start: date
    end: date
    missing: list[date]
    rows: dict[date, dict[str, Any]]
    inserted: int = 0
    failed: list[date] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    dry_run: bool = False


def run(start: Optional[date] = None, end: Optional[date] = None, dry_run: bool = False,
        warehouse: Any = wh,
        fetch_daily_fn: Callable[[], tuple[Closes, list[str]]] = fetch_daily,
        fetch_weekly_fn: Callable[[], tuple[Closes, list[str]]] = fetch_weekly_by_end,
        fetch_fng_fn: Callable[[int], tuple[dict[date, int], list[str]]] =
        fear_greed_api.fetch_fear_greed_history,
        fetch_macro_fn: Callable[..., tuple[dict, list[str]]] = fetch_macro_series,
        today: Optional[date] = None) -> GapResult:
    """Wyznacza brakujace dni w [start, end], buduje wiersze i (poza dry-run) wstawia je.

    Zrodla sa wstrzykiwane (testy bez sieci). Blad zapisu pojedynczego dnia nie
    przerywa reszty — trafia do `failed`, a skrypt konczy sie wtedy kodem 1."""
    today = today or utc_today()
    start, end = resolve_range(start, end, today)
    warnings: list[str] = []

    try:
        existing = warehouse.read_reading_dates(start, end)
    except Exception as exc:
        if not dry_run:
            raise
        # Podglad bez dostepu do BQ: pokaz caly zakres, ale powiedz o tym wprost.
        warnings.append(f"Nie udalo sie odczytac istniejacych dni z BigQuery ({exc}) — "
                        f"podglad pokazuje CALY zakres, nie tylko luki.")
        existing = set()

    missing = missing_dates(start, end, existing)
    if not missing:
        return GapResult(start, end, [], {}, warnings=warnings, dry_run=dry_run)

    daily, w = fetch_daily_fn()
    warnings += w
    weekly, w = fetch_weekly_fn()
    warnings += w
    fng, w = fetch_fng_fn((today - missing[0]).days + 5)
    warnings += w
    macro, w = fetch_macro_fn(missing[0], today)
    warnings += w

    rows, w = build_rows(missing, daily, weekly, fng, macro)
    warnings += w
    result = GapResult(start, end, missing, rows, warnings=warnings, dry_run=dry_run)
    if dry_run or not rows:
        return result

    warehouse.ensure_dataset()
    warehouse.ensure_readings_table()
    for day in sorted(rows):
        try:
            result.inserted += warehouse.insert_reading_if_absent(day, rows[day])
        except Exception as exc:
            result.failed.append(day)
            result.warnings.append(f"Zapis {day} nie powiodl sie: {exc}")
    return result
