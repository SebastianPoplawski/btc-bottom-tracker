"""
pipeline_health.py — krok 23 (swiezosc danych z automatu)
=========================================================
Czysta logika (bez Streamlita, bez sieci): czy dzienny cron `ingest-daily`
nadal dopisuje wiersze do historii w BigQuery.

Po co: naglowek dashboardu pokazywal dotad tylko wiek ostatniego wpisu RECZNEGO
(arkusz). Gdy stanal automat (np. GitHub wylaczyl zaplanowany workflow po 60
dniach bez aktywnosci w repo), nic tego nie sygnalizowalo — wykresy po prostu
urywaly sie na starej dacie. Ten modul dostarcza ocene, a UI pokazuje baner.

Daty porownujemy w UTC: cron zapisuje `reading_date` jako date.today() na
runnerze GitHuba (UTC), wiec lokalna strefa moglaby dawac falszywy +/- 1 dzien.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any, Iterable, Optional

# Ostatni wiersz starszy niz tyle dni = automat stoi. Przy sprawnym cronie
# najnowszy wiersz ma 0-1 dni (przed dziennym przebiegiem — wczorajszy);
# 2 dni toleruja pojedynczy pominiety/opozniony przebieg.
AUTO_STALE_AFTER_DAYS = 2


@dataclass(frozen=True)
class AutoFreshness:
    latest_date: Optional[date]   # najnowszy reading_date w historii (None = brak wierszy)
    age_days: Optional[int]       # ile dni temu (None = brak wierszy)
    is_stale: bool                # True = automat nie pisze od ponad `stale_after` dni


def _to_date(value: Any) -> Optional[date]:
    """date / datetime / pandas.Timestamp / napis ISO -> date. Braki (None, NaN, NaT) -> None."""
    if value is None or value != value:          # NaN i NaT nie sa rowne samym sobie
        return None
    if isinstance(value, datetime):              # takze pandas.Timestamp (podklasa datetime)
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def latest_history_date(values: Iterable[Any]) -> Optional[date]:
    """Najnowsza poprawna data z kolumny `reading_date` (None gdy brak)."""
    dates = [d for d in (_to_date(v) for v in values) if d is not None]
    return max(dates) if dates else None


def assess_auto_freshness(values: Iterable[Any], today: Optional[date] = None,
                          stale_after: int = AUTO_STALE_AFTER_DAYS) -> AutoFreshness:
    """Ocena swiezosci historii zapisywanej przez automat.

    Pusta historia tez jest "nieswieza" (automat nie zapisal ani jednego dnia w
    odczytanym oknie). Gdy historii nie udalo sie w ogole odczytac, NIE wolaj tej
    funkcji — brak dostepu do BigQuery to inny problem, raportowany osobno."""
    today = today or datetime.now(timezone.utc).date()
    latest = latest_history_date(values)
    if latest is None:
        return AutoFreshness(None, None, True)
    age = (today - latest).days
    return AutoFreshness(latest, age, age > stale_after)
