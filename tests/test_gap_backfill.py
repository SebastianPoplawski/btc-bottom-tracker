"""
test_gap_backfill.py — krok 22
==============================
Uzupelnianie luk w historii `indicator_readings`. Bez sieci i bez BigQuery:
zrodla sa wstrzykiwane, klient BQ podmieniony atrapa.

Obszary:
  (a) czysta logika: zakres, brakujace dni, srednie "na dzien", daty tygodni Krakena,
  (b) budowanie wierszy: cena wymagana, reszta opcjonalna, pola reczne NIGDY nie wchodza,
  (c) orkiestracja: dry-run nie pisze, zapis tylko brakujacych dni, blad jednego dnia
      nie przerywa reszty,
  (d) warehouse: insert_reading_if_absent NIE ma galezi UPDATE (insert-only),
  (e) parser historii Fear & Greed, CLI (kody wyjscia).

Uruchom z korzenia repo:
    python -m pytest tests/ -q
"""
from __future__ import annotations

import os
import sys
from datetime import date, datetime, timedelta, timezone

import pytest

_root = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(_root, "src", "warehouse"))
sys.path.insert(0, os.path.join(_root, "src", "ingestion"))
sys.path.insert(0, os.path.join(_root, "scripts"))

import bigquery_client as bq   # noqa: E402
import fear_greed_api as fga   # noqa: E402
import fred_api                # noqa: E402
import gap_backfill as gb      # noqa: E402
import backfill_gap as cli     # noqa: E402

TODAY = date(2026, 12, 6)


def _daily(first: date, n: int, start_price: float = 100.0) -> list[tuple[date, float]]:
    """n kolejnych dziennych zamkniec: 100, 101, 102, ... (latwe srednie)."""
    return [(first + timedelta(days=i), start_price + i) for i in range(n)]


# --------------------------------------------------------------------------- #
# (a) czysta logika
# --------------------------------------------------------------------------- #
def test_resolve_range_defaults_to_60_days_until_yesterday():
    start, end = gb.resolve_range(None, None, today=TODAY)
    assert end == date(2026, 12, 5)
    assert start == end - timedelta(days=gb.DEFAULT_LOOKBACK_DAYS)


def test_resolve_range_never_includes_today():
    # Koniec podany na dzis/przyszlosc jest przycinany do wczoraj (dzis nalezy do crona).
    _, end = gb.resolve_range(date(2026, 11, 9), date(2026, 12, 31), today=TODAY)
    assert end == date(2026, 12, 5)


def test_resolve_range_rejects_empty_and_oversized():
    with pytest.raises(ValueError):
        gb.resolve_range(date(2026, 12, 6), date(2026, 12, 6), today=TODAY)  # start > wczoraj
    with pytest.raises(ValueError):
        gb.resolve_range(date(2024, 1, 1), date(2026, 12, 1), today=TODAY)   # > MAX_RANGE_DAYS


def test_missing_dates_returns_only_gaps_in_order():
    existing = {date(2026, 11, 8), date(2026, 11, 10)}
    out = gb.missing_dates(date(2026, 11, 8), date(2026, 11, 11), existing)
    assert out == [date(2026, 11, 9), date(2026, 11, 11)]
    assert gb.missing_dates(date(2026, 11, 8), date(2026, 11, 8), existing) == []


def test_ma_as_of_uses_only_closes_known_on_that_day():
    closes = _daily(date(2026, 1, 1), 10)          # 100..109
    # Na 5 stycznia znane sa 100..104 -> srednia z ostatnich 3 = (102+103+104)/3.
    assert gb.ma_as_of(closes, date(2026, 1, 5), 3) == pytest.approx(103.0)
    # Pozniejsze zamkniecia (105..109) NIE moga wplywac na wczesniejszy dzien.
    assert gb.ma_as_of(closes, date(2026, 1, 5), 3) != gb.ma_as_of(closes, date(2026, 1, 10), 3)


def test_ma_as_of_none_when_window_incomplete():
    closes = _daily(date(2026, 1, 1), 10)
    assert gb.ma_as_of(closes, date(2026, 1, 2), 3) is None   # znane tylko 2 zamkniecia
    assert gb.ma_as_of([], date(2026, 1, 2), 3) is None


def test_kraken_weekly_dates_shift_to_last_day_of_week():
    # Kraken datuje tydzien jego poczatkiem; zamkniecie jest znane dopiero 6 dni pozniej.
    start_dated = [(date(2026, 11, 5), 70000.0), (date(2026, 11, 12), 60000.0)]
    by_end = gb.kraken_weekly_to_period_end(start_dated)
    assert by_end == [(date(2026, 11, 11), 70000.0), (date(2026, 11, 18), 60000.0)]
    # W srodku tygodnia (10.11) to zamkniecie nie moze jeszcze wchodzic do sredniej.
    assert gb.ma_as_of(by_end, date(2026, 11, 10), 1) is None
    assert gb.ma_as_of(by_end, date(2026, 11, 11), 1) == 70000.0


def test_macro_as_of_matches_cron_definitions():
    dff = [(date(2026, 8, 1), 3.50), (date(2026, 11, 1), 3.75), (date(2026, 12, 1), 4.00)]
    series = {fred_api.SERIES_FED_FUNDS: dff}
    out = gb.macro_as_of(series, date(2026, 11, 15))
    # Obserwacja z 1.12 jest z przyszlosci wzgledem 15.11 -> nie moze byc uzyta.
    assert out["fed_funds_rate"] == 3.75
    # Delta liczona ta sama funkcja co w cronie, na serii przycietej do dnia.
    assert out["fed_funds_delta_3m"] == pytest.approx(
        fred_api.compute_delta(dff[:2], fred_api.DELTA_3M_DAYS))
    assert "dxy_proxy" not in out and "m2_yoy" not in out   # brak serii -> brak pol


# --------------------------------------------------------------------------- #
# (b) budowanie wierszy
# --------------------------------------------------------------------------- #
def test_build_rows_price_required_other_fields_optional():
    daily = _daily(date(2026, 11, 1), 12)             # 1..12 listopada
    days = [date(2026, 11, 9), date(2026, 11, 10), date(2026, 11, 20)]  # 20.11 bez swiecy
    fng = {date(2026, 11, 9): 31}

    rows, warnings = gb.build_rows(days, daily, weekly_by_end=[], fng=fng)

    assert set(rows) == {date(2026, 11, 9), date(2026, 11, 10)}   # 20.11 pominiety
    assert rows[date(2026, 11, 9)]["price_usd"] == 108.0           # zamkniecie tego dnia
    assert rows[date(2026, 11, 9)]["fear_greed"] == 31
    assert "fear_greed" not in rows[date(2026, 11, 10)]            # brak -> NULL, nie zero
    # Za krotka historia -> MA puste (nie liczymy z niepelnego okna).
    for key in ("ma_200w", "ma_111d", "ma_350d"):
        assert key not in rows[date(2026, 11, 9)]
    assert any("Brak dziennego zamkniecia" in w for w in warnings)
    assert any("'ma_350d' niedostepne" in w for w in warnings)


def test_build_rows_never_fills_manual_indicators():
    # Wskazniki reczne nie maja zrodla historycznego — backfill nie moze ich wymyslac.
    manual = {"mvrv_z_score", "nupl", "whale_accumulating", "whale_ratio",
              "etf_flows_usd_7d", "days_since_ath", "ath_date", "halving_date"}
    daily = _daily(date(2025, 11, 1), 400)
    weekly = [(date(2022, 1, 2) + timedelta(weeks=i), 50000.0) for i in range(260)]
    series = {fred_api.SERIES_FED_FUNDS: [(date(2026, 1, 1), 3.5), (date(2026, 11, 1), 3.75)]}

    rows, _ = gb.build_rows([date(2026, 11, 20)], daily, weekly, {date(2026, 11, 20): 12}, series)

    values = rows[date(2026, 11, 20)]
    assert manual.isdisjoint(values)
    # Wszystko, co wstawiamy, musi byc kolumna znana warehouse (inaczej zapis by ja zgubil).
    assert set(values) <= {name for name, _ in bq._READING_FIELDS}
    assert values["ma_200w"] == 50000.0
    assert values["ma_111d"] is not None and values["ma_350d"] is not None
    assert "backfill" in values["notes"]


# --------------------------------------------------------------------------- #
# (c) orkiestracja
# --------------------------------------------------------------------------- #
class _FakeWarehouse:
    def __init__(self, existing=(), fail_on=()):
        self.existing = set(existing)
        self.fail_on = set(fail_on)
        self.inserted: list[tuple[date, dict]] = []
        self.ensured = 0

    def read_reading_dates(self, start, end):
        return {d for d in self.existing if start <= d <= end}

    def ensure_dataset(self):
        self.ensured += 1

    def ensure_readings_table(self):
        self.ensured += 1

    def insert_reading_if_absent(self, day, values):
        if day in self.fail_on:
            raise RuntimeError("BQ down")
        self.inserted.append((day, values))
        return 1


def _run(warehouse, **kw):
    daily = _daily(date(2026, 11, 1), 35)   # 1.11 .. 5.12
    return gb.run(
        start=date(2026, 11, 7), end=date(2026, 11, 11), warehouse=warehouse,
        fetch_daily_fn=lambda: (daily, []),
        fetch_weekly_fn=lambda: ([], ["tygodniowe niedostepne"]),
        fetch_fng_fn=lambda limit: ({date(2026, 11, 9): 40}, []),
        fetch_macro_fn=lambda start, today: ({}, []),
        today=TODAY, **kw)


def test_run_inserts_only_missing_days():
    wh = _FakeWarehouse(existing={date(2026, 11, 7), date(2026, 11, 8)})
    res = _run(wh)

    assert res.missing == [date(2026, 11, 9), date(2026, 11, 10), date(2026, 11, 11)]
    assert [d for d, _ in wh.inserted] == res.missing     # istniejace dni nietkniete
    assert res.inserted == 3 and res.failed == []
    assert wh.ensured == 2
    assert "tygodniowe niedostepne" in res.warnings        # ostrzezenia zrodel przechodza dalej


def test_run_dry_run_writes_nothing():
    wh = _FakeWarehouse()
    res = _run(wh, dry_run=True)

    assert len(res.rows) == 5 and res.dry_run
    assert wh.inserted == [] and wh.ensured == 0           # zadnego zapisu ani DDL


def test_run_no_gaps_skips_fetching():
    full = {date(2026, 11, 7) + timedelta(days=i) for i in range(5)}

    def _boom(*a, **k):
        raise AssertionError("bez luk nie pobieramy zadnych zrodel")

    res = gb.run(start=date(2026, 11, 7), end=date(2026, 11, 11),
                 warehouse=_FakeWarehouse(existing=full),
                 fetch_daily_fn=_boom, fetch_weekly_fn=_boom,
                 fetch_fng_fn=_boom, fetch_macro_fn=_boom, today=TODAY)
    assert res.missing == [] and res.rows == {}


def test_run_one_failed_day_does_not_stop_the_rest():
    wh = _FakeWarehouse(fail_on={date(2026, 11, 9)})
    res = _run(wh)

    assert res.failed == [date(2026, 11, 9)]
    assert res.inserted == 4
    assert any("2026-11-09" in w for w in res.warnings)


def test_run_dry_run_without_bigquery_still_previews():
    class _NoBq(_FakeWarehouse):
        def read_reading_dates(self, start, end):
            raise RuntimeError("brak poswiadczen")

    res = _run(_NoBq(), dry_run=True)
    assert len(res.rows) == 5
    assert any("CALY zakres" in w for w in res.warnings)
    # Poza dry-run brak dostepu do BQ musi byc glosnym bledem, nie cichym "wstaw wszystko".
    with pytest.raises(RuntimeError):
        _run(_NoBq(), dry_run=False)


# --------------------------------------------------------------------------- #
# (d) warehouse: insert-only
# --------------------------------------------------------------------------- #
class _FakeJob:
    num_dml_affected_rows = 1

    def result(self):
        return []


class _FakeClient:
    def __init__(self):
        self.calls: list[tuple[str, object]] = []

    def query(self, sql, job_config=None):
        self.calls.append((sql, job_config))
        return _FakeJob()


def test_insert_reading_if_absent_has_no_update_branch(monkeypatch):
    client = _FakeClient()
    monkeypatch.setattr(bq, "get_client", lambda: client)
    monkeypatch.setattr(bq, "PROJECT_ID", "test-proj")

    affected = bq.insert_reading_if_absent(date(2026, 11, 9), {"price_usd": 76000.5})

    assert affected == 1
    sql, cfg = client.calls[0]
    assert "WHEN NOT MATCHED THEN INSERT" in sql
    # Kluczowa gwarancja: istniejacego wiersza nie da sie tym nadpisac.
    assert "WHEN MATCHED" not in sql and "UPDATE" not in sql
    params = {p.name: p.value for p in cfg.query_parameters}
    assert params["reading_date"] == date(2026, 11, 9)
    assert str(params["price_usd"]) == "76000.5"            # NUMERIC przez Decimal
    assert params["mvrv_z_score"] is None                    # niepodane -> NULL


def test_read_reading_dates_selects_single_column_in_range(monkeypatch):
    client = _FakeClient()
    monkeypatch.setattr(bq, "get_client", lambda: client)
    monkeypatch.setattr(bq, "PROJECT_ID", "test-proj")

    assert bq.read_reading_dates(date(2026, 11, 1), date(2026, 11, 30)) == set()
    sql, cfg = client.calls[0]
    assert "SELECT reading_date" in sql and "SELECT *" not in sql   # oszczedny skan
    assert {p.name for p in cfg.query_parameters} == {"start", "end"}


# --------------------------------------------------------------------------- #
# (e) parser historii F&G + CLI
# --------------------------------------------------------------------------- #
def _ts(d: date) -> str:
    return str(int(datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp()))


def test_parse_fng_history_maps_utc_days_and_skips_garbage():
    payload = {"data": [
        {"value": "9", "timestamp": _ts(date(2026, 12, 5))},
        {"value": "27", "timestamp": _ts(date(2026, 12, 4))},
        {"value": "abc", "timestamp": _ts(date(2026, 12, 3))},   # niepoprawna wartosc
        {"value": "150", "timestamp": _ts(date(2026, 12, 2))},   # poza zakresem
        {"value": "50"},                                          # brak timestampu
    ]}
    assert fga._parse_fng_history(payload) == {date(2026, 12, 5): 9, date(2026, 12, 4): 27}
    assert fga._parse_fng_history({}) == {}
    assert fga._parse_fng_history(None) == {}


def test_cli_exit_codes(monkeypatch, capsys):
    def _result(**kw):
        base = dict(start=date(2026, 11, 9), end=date(2026, 11, 10),
                    missing=[date(2026, 11, 9)],
                    rows={date(2026, 11, 9): {"price_usd": 76000.0}})
        base.update(kw)
        return gb.GapResult(**base)

    monkeypatch.delenv("BTT_START", raising=False)
    monkeypatch.delenv("BTT_END", raising=False)
    monkeypatch.delenv("BTT_DRY_RUN", raising=False)

    monkeypatch.setattr(cli.gap_backfill, "run", lambda **kw: _result(inserted=1))
    assert cli.main([]) == 0
    assert "wstawiono 1 z 1" in capsys.readouterr().out

    # Nieudany zapis -> exit 1 (Actions ma pokazac blad).
    monkeypatch.setattr(cli.gap_backfill, "run",
                        lambda **kw: _result(failed=[date(2026, 11, 9)]))
    assert cli.main([]) == 1

    # Sa luki, ale nie udalo sie zbudowac zadnego wiersza (brak cen) -> tez exit 1.
    monkeypatch.setattr(cli.gap_backfill, "run", lambda **kw: _result(rows={}))
    assert cli.main([]) == 1


def test_cli_reads_parameters_from_env(monkeypatch):
    seen = {}

    def _fake_run(**kw):
        seen.update(kw)
        return gb.GapResult(start=kw["start"], end=kw["end"], missing=[], rows={},
                            dry_run=kw["dry_run"])

    monkeypatch.setattr(cli.gap_backfill, "run", _fake_run)
    monkeypatch.setenv("BTT_START", "2026-11-09")
    monkeypatch.setenv("BTT_END", "")            # puste z workflow = zakres domyslny
    monkeypatch.setenv("BTT_DRY_RUN", "1")

    assert cli.main([]) == 0
    assert seen == {"start": date(2026, 11, 9), "end": None, "dry_run": True}
