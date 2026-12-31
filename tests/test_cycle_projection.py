"""
test_cycle_projection.py — krok 28
Testy czystej logiki projekcji cyklicznej (src/logic/cycle_projection.py).
"""
from __future__ import annotations

import math
import os
import sys
from datetime import date

import pandas as pd
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src", "logic"))
import cycle_projection as cp  # noqa: E402


def raw():
    return {
        "completed_cycles": [
            {"label": "A", "peak_date": "2011-06-08", "peak_usd": 100, "bottom_date": "2011-11-18", "bottom_usd": 10},
            {"label": "B", "peak_date": "2013-12-04", "peak_usd": 1000, "bottom_date": "2015-01-14", "bottom_usd": 200},
            {"label": "C", "peak_date": "2017-12-17", "peak_usd": 10000, "bottom_date": "2018-12-15", "bottom_usd": 3000},
            {"label": "D", "peak_date": "2021-11-10", "peak_usd": 50000, "bottom_date": "2022-11-21", "bottom_usd": 20000},
        ],
        "current_cycle": {"label": "E", "peak_date": "2025-10-06", "peak_usd": 100000},
    }


def test_repo_config_loads_and_drawdowns_shrink():
    h = cp.load_cycle_history()
    dds = [c.drawdown_pct for c in h.completed]
    assert len(dds) == 4
    assert all(a > b for a, b in zip(dds, dds[1:]))          # malejące spadki
    assert 75 < dds[-1] < 80 and dds[0] > 90
    assert h.current.peak_date == date(2025, 10, 6)


def test_extrapolate_linear_sequence_is_exact():
    m = cp.extrapolate_next([90.0, 80.0, 70.0, 60.0])
    assert set(m) == set(cp.METHOD_LABELS)
    for v in m.values():
        assert v == pytest.approx(50.0)


def test_extrapolate_three_points_has_no_last3():
    m = cp.extrapolate_next([3.0, 2.0, 1.5])
    assert "trend_last3" not in m and m["last_step"] == pytest.approx(1.0)


def test_extrapolate_needs_two_points():
    with pytest.raises(ValueError):
        cp.extrapolate_next([1.0])


def test_bands_from_linear_drawdowns():
    # spadki 90/80/70/60 -> 50% od ATH 100k -> dno 50k (wszystkie metody zgodne)
    s = cp.compute_cycle_projection(cp.parse_cycle_history(raw()), as_of=date(2026, 12, 6))
    assert s.drawdown_band.low == pytest.approx(50.0)
    assert s.drawdown_band.high == pytest.approx(50.0)
    assert s.bottom_band_usd.low == pytest.approx(50000)
    # mnożniki: 1000/10=100, 10000/200=50, 50000/3000≈16.7, 100000/20000=5
    assert [round(m, 1) for _, m in s.rises] == [100.0, 50.0, 16.7, 5.0]
    assert s.rise_band.low <= s.rise_band.high
    assert s.next_peak_band_usd.low == pytest.approx(s.bottom_band_usd.low * s.rise_band.low)
    assert s.days_since_ath == (date(2026, 12, 6) - date(2025, 10, 6)).days


def test_current_drawdown_and_position_inside():
    h = cp.parse_cycle_history(raw())
    s = cp.compute_cycle_projection(h, current_price=50000)
    assert s.current_drawdown_pct == pytest.approx(50.0)
    assert s.position == "inside"
    assert "mieści się" in cp.position_text(s)


def test_low_from_history_since_ath_only():
    h = cp.parse_cycle_history(raw())
    hist = pd.DataFrame({
        "reading_date": [date(2025, 1, 1), date(2025, 11, 1), date(2026, 3, 1)],
        "price_usd": [10000.0, 70000.0, float("nan")],
    })
    s = cp.compute_cycle_projection(h, current_price=80000, price_history=hist)
    assert s.low_so_far_usd == pytest.approx(70000)        # 10k sprzed ATH pominięte, NaN też
    assert s.max_drawdown_so_far_pct == pytest.approx(30.0)
    assert s.position == "above"


def test_position_below_band():
    s = cp.compute_cycle_projection(cp.parse_cycle_history(raw()), current_price=30000)
    assert s.position == "below"
    assert "nie potwierdza" in cp.position_text(s)


def test_no_price_no_position():
    s = cp.compute_cycle_projection(cp.parse_cycle_history(raw()))
    assert s.current_drawdown_pct is None and s.position is None
    assert cp.position_text(s) is None


def test_price_above_ath_warns():
    s = cp.compute_cycle_projection(cp.parse_cycle_history(raw()), current_price=120000)
    assert any("powyżej ATH" in w for w in s.warnings)


def test_next_peak_vs_ath_text_repo_config():
    s = cp.compute_cycle_projection(cp.load_cycle_history(), current_price=46000)
    txt = cp.next_peak_vs_ath_text(s)
    assert txt and "ATH" in txt


@pytest.mark.parametrize("mutate,msg", [
    (lambda r: r["completed_cycles"][0].update(bottom_usd=200), "nie jest niżej"),
    (lambda r: r["completed_cycles"][0].update(bottom_date="2010-01-01"), "po dacie szczytu"),
    (lambda r: r["completed_cycles"][1].update(peak_usd=-5), "dodatnia"),
    (lambda r: r["current_cycle"].update(peak_date="2022-01-01"), "ATH bieżącego"),
    (lambda r: r.update(completed_cycles=r["completed_cycles"][:1]), "co najmniej 2"),
])
def test_validation_errors(mutate, msg):
    r = raw()
    mutate(r)
    with pytest.raises(ValueError, match=msg):
        cp.parse_cycle_history(r)


def test_no_trade_language_in_texts():
    s = cp.compute_cycle_projection(cp.load_cycle_history(), current_price=46000)
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src", "ui"))
    import text_pl as T
    blob = " ".join(filter(None, [cp.position_text(s), cp.next_peak_vs_ath_text(s),
                                  cp.step_method_text(s), T.CYCLE_NOTE])).lower()
    for word in ("kup", "sprzedaj", "rekomend"):
        assert word not in blob
    assert "nie prognoz" in blob


# --- wzrosty dno -> szczyt w poprzednich cyklach -------------------------------
def test_rise_legs_match_rise_multiples():
    h = cp.parse_cycle_history(raw())
    legs = cp.rise_legs(h)
    assert [round(l.multiple, 6) for l in legs] == [round(m, 6) for _, m in cp.rise_multiples(h)]
    assert legs[0].label == "2011–2013" and legs[-1].peak_usd == 100000
    assert legs[0].gain_pct == pytest.approx((1000 / 10 - 1) * 100)
    assert legs[-1].days == (date(2025, 10, 6) - date(2022, 11, 21)).days


def test_summarize_rises_repo_config():
    h = cp.load_cycle_history()
    st_ = cp.compute_cycle_projection(h)
    s = cp.summarize_rises(h, st_.rise_band)
    mults = [l.multiple for l in s.legs]
    assert all(a > b for a, b in zip(mults, mults[1:]))        # malejące mnożniki
    assert all(f > 1 for f in s.shrink_factors)
    assert all(33 < m < 37 for m in s.months_last3)            # ~35 mies.
    txt = " ".join(cp.rise_conclusions(s))
    assert "nie jest potwierdzone" in txt
    for word in ("kup", "sprzeda"):
        assert word not in txt.lower()


def test_rise_conclusions_without_band():
    s = cp.summarize_rises(cp.parse_cycle_history(raw()))
    txt = " ".join(cp.rise_conclusions(s))
    assert "Przedłużenie" not in txt and "Najwcześniejszy (2011–2013)" in txt


# --- krok 30: mnożnik maleje o stałą część ---------------------------------------
def test_share_extrapolation_exact_and_above_one():
    # log10: 8, 4, 2 -> każdy o połowę mniejszy -> następny 1 -> ×10
    m = cp.extrapolate_multiples_share([1e8, 1e4, 1e2])
    assert all(v == pytest.approx(10.0) for v in m.values())
    # długie przedłużanie: stały krok schodzi < 1 (sprzeczność), stała część nigdy
    step, share = [578.6, 129.8, 22.1, 8.16], [578.6, 129.8, 22.1, 8.16]
    for _ in range(3):
        step.append(cp.extrapolate_multiples_step(step)["trend_all"])
        share.append(cp.extrapolate_multiples_share(share)["trend_all"])
    assert min(step) < 1.0 < min(share)


def test_share_extrapolation_rejects_multiple_of_one():
    with pytest.raises(ValueError, match="większy niż 1"):
        cp.extrapolate_multiples_share([3.0, 1.0])


def test_next_peak_uses_share_and_keeps_step_for_comparison():
    s = cp.compute_cycle_projection(cp.load_cycle_history())
    mults = [m for _, m in s.rises]
    assert s.rise_band.by_method == cp.extrapolate_multiples_share(mults)
    assert s.rise_band_step.by_method == cp.extrapolate_multiples_step(mults)
    assert s.next_peak_band_usd.low == pytest.approx(s.bottom_band_usd.low * s.rise_band.low)
    assert s.next_peak_band_step_usd.high == pytest.approx(
        s.bottom_band_usd.high * s.rise_band_step.high)
    assert "53–110 tys. USD" in cp.step_method_text(s)


def test_new_method_can_still_land_below_ath():
    # Metoda nie gwarantuje nowego ATH: głębokie dna i małe mnożniki dają pasmo poniżej.
    r = raw()
    for c, low in zip(r["completed_cycles"], (20, 300, 4000, 25000)):
        c["bottom_usd"] = low
    r["current_cycle"]["peak_usd"] = 60000
    s = cp.compute_cycle_projection(cp.parse_cycle_history(r))
    assert s.next_peak_band_usd.low < 60000
