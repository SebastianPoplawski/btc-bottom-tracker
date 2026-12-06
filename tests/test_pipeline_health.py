"""
test_pipeline_health.py — krok 23
=================================
Swiezosc danych z automatu (baner "automat stoi"). Bez sieci, bez Streamlita:
czysta logika z src/logic/pipeline_health.py + tresc komunikatu z text_pl.

Uruchom z korzenia repo:
    python -m pytest tests/ -q
"""
from __future__ import annotations

import os
import sys
from datetime import date, datetime

import pandas as pd

_root = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(_root, "src", "logic"))
sys.path.insert(0, os.path.join(_root, "src", "ui"))

import pipeline_health as ph   # noqa: E402
import text_pl as T            # noqa: E402

TODAY = date(2026, 12, 6)


def test_fresh_history_is_not_stale():
    # Przed dziennym przebiegiem crona najnowszy wiersz jest wczorajszy — to norma.
    for latest, age in ((date(2026, 12, 6), 0), (date(2026, 12, 5), 1), (date(2026, 12, 4), 2)):
        res = ph.assess_auto_freshness([date(2026, 11, 1), latest], today=TODAY)
        assert res.latest_date == latest and res.age_days == age
        assert res.is_stale is False


def test_stale_only_after_more_than_two_days():
    res = ph.assess_auto_freshness([date(2026, 12, 3)], today=TODAY)
    assert res.age_days == 3 and res.is_stale is True


def test_real_incident_cron_stopped_on_november_8():
    # Rzeczywisty przypadek: ostatni wiersz 2026-11-08, dashboard ogladany 2026-12-05.
    res = ph.assess_auto_freshness([date(2026, 11, 7), date(2026, 11, 8)],
                                   today=date(2026, 12, 5))
    assert res.is_stale and res.age_days == 27 and res.latest_date == date(2026, 11, 8)


def test_empty_history_counts_as_stale():
    res = ph.assess_auto_freshness([], today=TODAY)
    assert res == ph.AutoFreshness(None, None, True)


def test_accepts_pandas_and_string_dates_and_ignores_gaps():
    # Kolumna reading_date z BigQuery bywa date, Timestamp albo napisem; braki pomijamy.
    series = pd.Series([pd.Timestamp("2026-12-01"), pd.NaT, None, float("nan"),
                        "2026-12-04", datetime(2026, 12, 2, 13, 0), "smieci"], dtype="object")
    assert ph.latest_history_date(series) == date(2026, 12, 4)
    assert ph.assess_auto_freshness(series, today=TODAY).is_stale is False


def test_latest_date_is_max_not_last_row():
    # Historia nie musi byc posortowana — liczy sie najnowsza data, nie ostatni wiersz.
    assert ph.latest_history_date([date(2026, 12, 5), date(2026, 11, 1)]) == date(2026, 12, 5)


def test_custom_threshold():
    assert ph.assess_auto_freshness([date(2026, 12, 3)], today=TODAY, stale_after=5).is_stale is False


def test_message_names_date_age_and_links_to_actions():
    msg = T.auto_stale_message(date(2026, 11, 8), 27)
    assert "27 dni" in msg and "2026-11-08" in msg
    assert T.INGEST_ACTIONS_URL in msg and "actions/workflows/ingest.yml" in msg
    assert "ingest-daily" in msg and "backfill-gap" in msg


def test_message_for_empty_history_and_custom_url():
    msg = T.auto_stale_message(None, None, actions_url="https://example.test/actions")
    assert "żadnego dnia" in msg
    assert "(https://example.test/actions)" in msg


def test_message_is_descriptive_not_advice():
    # Zasada projektu: zadnego jezyka kup/sprzedaj w UI.
    msg = T.auto_stale_message(date(2026, 11, 8), 27).lower()
    for word in ("kup", "sprzeda", "okazj"):
        assert word not in msg
