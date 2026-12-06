"""
backfill_gap.py — uzupelnianie luk w historii `indicator_readings` (krok 22)
===========================================================================
Dopisuje do BigQuery dni, ktorych brakuje w historii (np. po okresie, w ktorym
cron ingestu byl wylaczony). Logika: src/ingestion/gap_backfill.py.

Bezpieczenstwo zapisu:
  - wstawiane sa TYLKO dni, ktorych w tabeli nie ma (insert-only; istniejace
    wiersze — w tym te z recznymi wskaznikami — pozostaja nietkniete),
  - powtorne uruchomienie jest bezpieczne (drugi raz nie ma juz czego wstawic),
  - dzisiejszy dzien nigdy nie jest uzupelniany (nalezy do crona).

Uzupelniane pola: price_usd (zamkniecie dnia), ma_200w, ma_111d, ma_350d,
fear_greed, makro FRED. Wskazniki reczne (MVRV-Z, NUPL, wieloryby, ETF) zostaja
PUSTE — nikt ich w tych dniach nie odczytal.

Poswiadczenia i konfiguracja jak w reszcie aplikacji (klucz NIGDY w kodzie):
  GOOGLE_APPLICATION_CREDENTIALS, GCP_PROJECT_ID, BQ_DATASET, BQ_LOCATION,
  FRED_API_KEY (opcjonalnie — bez niego pola makro zostaja puste).

Przyklad (Windows / PowerShell, z korzenia repo, .venv aktywny):
  python scripts\\backfill_gap.py --dry-run                      # podglad, 60 dni wstecz
  python scripts\\backfill_gap.py --start 2026-11-09 --end 2026-12-04

W GitHub Actions: workflow `backfill-gap` (Run workflow). Parametry mozna tez
podac przez env: BTT_START, BTT_END, BTT_DRY_RUN=1.
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import date
from typing import Optional

# Importy jak w backfill_history.py — uruchamiane z korzenia repo.
_here = os.path.dirname(os.path.abspath(__file__))
_root = os.path.join(_here, "..")
sys.path.insert(0, os.path.join(_root, "src", "ingestion"))
sys.path.insert(0, os.path.join(_root, "src", "warehouse"))
import gap_backfill  # type: ignore  # noqa: E402

_SHOW = ("price_usd", "ma_200w", "ma_111d", "ma_350d", "fear_greed",
         "fed_funds_rate", "dxy_proxy", "m2_yoy")


def _parse_date(raw: Optional[str], field: str) -> Optional[date]:
    """Pusty napis = brak (wtedy dziala zakres domyslny). Format: YYYY-MM-DD."""
    if raw is None or str(raw).strip() == "":
        return None
    try:
        return date.fromisoformat(str(raw).strip())
    except ValueError:
        sys.exit(f"'{field}' musi byc w formacie YYYY-MM-DD (podano: '{raw}').")


def _fmt(val) -> str:
    if val is None:
        return "-"
    if isinstance(val, float):
        return f"{val:,.2f}"
    return str(val)


def report(res: "gap_backfill.GapResult") -> None:
    """Czytelny log przebiegu (widoczny w GitHub Actions)."""
    print(f"Zakres: {res.start} .. {res.end}")
    print(f"Brakujace dni w BigQuery: {len(res.missing)}")
    if res.missing:
        print(f"  od {res.missing[0]} do {res.missing[-1]}")
    if res.rows:
        print("\n" + "  ".join(["reading_date"] + [f"{c:>14s}" for c in _SHOW]))
        for day in sorted(res.rows):
            vals = res.rows[day]
            print("  ".join([f"{day}  "] + [f"{_fmt(vals.get(c)):>14s}" for c in _SHOW]))
    for w in res.warnings:
        print(f"  ! {w}")

    if res.dry_run:
        print(f"\n--dry-run: {len(res.rows)} wierszy gotowych do wstawienia (nic nie zapisano).")
    else:
        print(f"\nGotowe — wstawiono {res.inserted} z {len(res.rows)} przygotowanych wierszy.")
        if res.failed:
            print(f"NIEUDANE zapisy: {len(res.failed)} ({res.failed[0]}..{res.failed[-1]}).")


def main(argv: Optional[list[str]] = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")  # Windows cp1252 safe
    except Exception:
        pass

    p = argparse.ArgumentParser(description="Uzupelnij brakujace dni w indicator_readings.")
    p.add_argument("--start", default=os.getenv("BTT_START"),
                   help="pierwszy dzien zakresu YYYY-MM-DD (domyslnie: 60 dni przed --end)")
    p.add_argument("--end", default=os.getenv("BTT_END"),
                   help="ostatni dzien zakresu YYYY-MM-DD (domyslnie: wczoraj, UTC)")
    p.add_argument("--dry-run", action="store_true",
                   default=os.getenv("BTT_DRY_RUN") == "1",
                   help="pokaz co zostaloby wstawione, bez zapisu do BigQuery")
    args = p.parse_args(argv)

    print("Backfill luk: historia API -> BigQuery (insert-only)")
    try:
        res = gap_backfill.run(start=_parse_date(args.start, "start"),
                               end=_parse_date(args.end, "end"),
                               dry_run=args.dry_run)
    except ValueError as exc:
        sys.exit(str(exc))

    report(res)
    # Obserwowalnosc (jak run_ingest): nieudany zapis = exit 1, by Actions pokazal blad.
    # Brak cen przy istniejacych lukach to tez blad — nic nie uzupelniono.
    if res.failed or (res.missing and not res.rows):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
