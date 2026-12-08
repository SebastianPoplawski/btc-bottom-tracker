"""Nagłówek świeżości: cena na żywo osobno od daty ręcznych wpisów w arkuszu."""
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src", "ui"))
import text_pl as T  # noqa: E402


def test_live_price_time_and_manual_date_both_shown():
    msg = T.header_freshness_message(
        "Najnowszy odczyt 2026-12-06 (sprzed 2 dni).", datetime(2026, 12, 8, 21, 5), 15)
    assert "na żywo, pobrane 08.12 21:05" in msg
    assert "co 15 min" in msg
    assert "Ręczne wpisy w arkuszu" in msg and "2026-12-06" in msg


def test_no_live_price_says_so():
    msg = T.header_freshness_message("Dane z dziś (2026-12-08).", None)
    assert "brak z API" in msg
    assert "2026-12-08" in msg
