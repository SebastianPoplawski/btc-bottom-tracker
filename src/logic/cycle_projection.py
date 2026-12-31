"""
cycle_projection.py — krok 28
=============================
Panel „Projekcja cykliczna": spadki BTC od szczytu do dna malały z cyklu na cykl
(~−94%, −87%, −84%, −78%), a wzrosty od dna do kolejnego szczytu też (×578, ×130,
×22, ×8). Ten moduł ekstrapoluje oba ciągi o jeden krok i zwraca ORIENTACYJNE pasma:
  * pasmo spadku od ATH bieżącego cyklu -> pasmo ceny dna,
  * pasmo mnożnika dno->szczyt -> pasmo kolejnego szczytu (liczone od pasma dna).

Mnożniki (krok 30, zmiana z 2026-12-31): każdy wzrost maleje o podobną CZĘŚĆ (logarytm
mnożnika kurczy się proporcjonalnie), a nie o stały KROK. Stały krok po 1–2 cyklach
daje mnożnik < 1, czyli „szczyt" poniżej dna, od którego się go liczy — sprzeczność
z definicją. Pasmo starej metody zostaje w stanie jako porównanie.

CZYSTA logika: bez Streamlita i bez sieci. Dane cykli w `data/cycle_history.json`
(konfiguracja, nie kod). Panel to KONTEKST — nie wchodzi do composite dna/szczytu.
Ekstrapolacja z 4 punktów: pokazuje zakres wynikający z wzorca, nie prognozę.
"""

from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Iterable, Optional

_THIS_DIR = os.path.dirname(os.path.abspath(__file__))                  # .../src/logic
_REPO_ROOT = os.path.dirname(os.path.dirname(_THIS_DIR))
DEFAULT_PATH = os.getenv(
    "BTT_CYCLE_HISTORY_PATH", os.path.join(_REPO_ROOT, "data", "cycle_history.json"))

# Metody ekstrapolacji (nazwy PL do tabeli w UI). Każda daje jedną wartość;
# pasmo = min..max z wszystkich metod. Celowo proste i jawne.
METHOD_LABELS = {
    "trend_all": "trend liniowy (wszystkie cykle)",
    "trend_last3": "trend liniowy (ostatnie 3)",
    "avg_step": "średnia zmiana między cyklami",
    "last_step": "ostatnia zmiana",
}


# --------------------------------------------------------------------------- #
# Konfiguracja cykli
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Cycle:
    label: str
    peak_date: date
    peak_usd: float
    bottom_date: Optional[date] = None
    bottom_usd: Optional[float] = None

    @property
    def drawdown_pct(self) -> Optional[float]:
        """Spadek szczyt->dno w % (dodatni, np. 77.6)."""
        if self.bottom_usd is None:
            return None
        return (1.0 - self.bottom_usd / self.peak_usd) * 100.0

    @property
    def days_peak_to_bottom(self) -> Optional[int]:
        if self.bottom_date is None:
            return None
        return (self.bottom_date - self.peak_date).days


@dataclass(frozen=True)
class CycleHistory:
    completed: tuple[Cycle, ...]
    current: Cycle                  # bieżący cykl: znany tylko szczyt (ATH)
    source_note: str = ""


def _to_date(v: Any) -> Optional[date]:
    if v is None or v == "":
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    return date.fromisoformat(str(v)[:10])


def _pos_float(v: Any, what: str) -> float:
    f = float(v)
    if not math.isfinite(f) or f <= 0:
        raise ValueError(f"{what}: wartość musi być dodatnia (jest {v!r}).")
    return f


def parse_cycle_history(raw: dict) -> CycleHistory:
    """Waliduje surowy JSON. Rzuca ValueError z czytelnym opisem błędu."""
    rows = raw.get("completed_cycles") or []
    if len(rows) < 2:
        raise ValueError("Potrzeba co najmniej 2 zakończonych cykli do ekstrapolacji.")
    completed = []
    for r in rows:
        label = str(r.get("label") or "?")
        c = Cycle(
            label=label,
            peak_date=_to_date(r["peak_date"]),
            peak_usd=_pos_float(r["peak_usd"], f"{label} peak_usd"),
            bottom_date=_to_date(r["bottom_date"]),
            bottom_usd=_pos_float(r["bottom_usd"], f"{label} bottom_usd"),
        )
        if c.bottom_usd >= c.peak_usd:
            raise ValueError(f"{label}: dno nie jest niżej niż szczyt.")
        if c.bottom_date is None or c.bottom_date <= c.peak_date:
            raise ValueError(f"{label}: data dna musi być po dacie szczytu.")
        completed.append(c)
    completed.sort(key=lambda c: c.peak_date)
    cur = raw.get("current_cycle") or {}
    current = Cycle(
        label=str(cur.get("label") or "bieżący"),
        peak_date=_to_date(cur["peak_date"]),
        peak_usd=_pos_float(cur["peak_usd"], "current_cycle peak_usd"),
    )
    if current.peak_date <= completed[-1].bottom_date:
        raise ValueError("ATH bieżącego cyklu musi być po dnie ostatniego cyklu.")
    meta = raw.get("_meta") or {}
    return CycleHistory(tuple(completed), current, str(meta.get("zrodlo") or ""))


def load_cycle_history(path: Optional[str] = None) -> CycleHistory:
    with open(path or DEFAULT_PATH, "r", encoding="utf-8") as fh:
        return parse_cycle_history(json.load(fh))


# --------------------------------------------------------------------------- #
# Ekstrapolacja
# --------------------------------------------------------------------------- #
def _linear_next(values: list[float]) -> float:
    """Regresja liniowa y ~ x (x = 0..n-1), wartość dla x = n."""
    n = len(values)
    if n == 1:
        return values[0]
    xm = (n - 1) / 2.0
    ym = sum(values) / n
    sxx = sum((i - xm) ** 2 for i in range(n))
    sxy = sum((i - xm) * (y - ym) for i, y in enumerate(values))
    slope = sxy / sxx
    return ym + slope * (n - xm)


def extrapolate_next(values: list[float]) -> dict[str, float]:
    """Kilka prostych ekstrapolacji ciągu o jeden krok (klucze z METHOD_LABELS)."""
    if len(values) < 2:
        raise ValueError("Za mało punktów do ekstrapolacji.")
    out = {
        "trend_all": _linear_next(values),
        "avg_step": values[-1] + (values[-1] - values[0]) / (len(values) - 1),
        "last_step": values[-1] + (values[-1] - values[-2]),
    }
    if len(values) >= 4:                       # przy 3 punktach = trend_all
        out["trend_last3"] = _linear_next(values[-3:])
    return {k: out[k] for k in METHOD_LABELS if k in out}


def extrapolate_multiples_step(multiples: list[float]) -> dict[str, float]:
    """Stara metoda (kroki 28–29): log10 mnożnika maleje o stały krok; może dać < 1."""
    return {k: 10 ** v for k, v in extrapolate_next([math.log10(m) for m in multiples]).items()}


def extrapolate_multiples_share(multiples: list[float]) -> dict[str, float]:
    """Metoda obecna (krok 30): log10 mnożnika maleje o stałą część.

    Ekstrapolacja liniowa log10(log10(m)); wynik dąży do 1, ale zawsze jest > 1.
    To samo `fixed_share` co w macro-technical-filter (mtf.site.pages.crypto).
    """
    if min(multiples) <= 1.0:
        raise ValueError("Mnożnik dno→szczyt musi być większy niż 1.")
    return {k: 10 ** (10 ** v) for k, v in extrapolate_next(
        [math.log10(math.log10(m)) for m in multiples]).items()}


def rise_multiples(history: CycleHistory) -> list[tuple[str, float]]:
    """Mnożniki dno -> kolejny szczyt (ostatni: dno ostatniego cyklu -> ATH bieżący)."""
    peaks = [c for c in history.completed[1:]] + [history.current]
    out = []
    for prev, nxt in zip(history.completed, peaks):
        out.append((f"{prev.bottom_date.year}→{nxt.peak_date.year}",
                    nxt.peak_usd / prev.bottom_usd))
    return out


@dataclass(frozen=True)
class Band:
    low: float
    high: float
    by_method: dict[str, float] = field(default_factory=dict)


@dataclass
class CycleProjectionState:
    history: CycleHistory
    drawdowns: list[tuple[str, float]]               # (cykl, spadek %)
    rises: list[tuple[str, float]]                   # (dno→szczyt, mnożnik)
    drawdown_band: Band                              # spadek % od ATH (dodatni)
    bottom_band_usd: Band                            # cena dna
    rise_band: Band                                  # mnożnik dno->szczyt
    next_peak_band_usd: Band                         # cena kolejnego szczytu
    rise_band_step: Band                             # mnożnik starą metodą (porównanie)
    next_peak_band_step_usd: Band                    # szczyt starą metodą (porównanie)
    current_price: Optional[float] = None
    current_drawdown_pct: Optional[float] = None
    low_so_far_usd: Optional[float] = None
    max_drawdown_so_far_pct: Optional[float] = None
    days_since_ath: Optional[int] = None
    position: Optional[str] = None                   # 'above' | 'inside' | 'below' pasma
    warnings: list[str] = field(default_factory=list)
    method_labels: dict[str, str] = field(default_factory=lambda: dict(METHOD_LABELS))


def _low_since(price_history: Any, since: date) -> Optional[float]:
    """Najniższa cena dzienna od `since` z DataFrame historii (reading_date, price_usd)."""
    if price_history is None or getattr(price_history, "empty", True):
        return None
    cols = getattr(price_history, "columns", [])
    if "price_usd" not in cols or "reading_date" not in cols:
        return None
    lows = []
    for d, p in zip(price_history["reading_date"], price_history["price_usd"]):
        try:
            dd = _to_date(d)
            pf = float(p)
        except (TypeError, ValueError):
            continue
        if dd is not None and dd >= since and math.isfinite(pf) and pf > 0:
            lows.append(pf)
    return min(lows) if lows else None


def compute_cycle_projection(
    history: CycleHistory,
    current_price: Optional[float] = None,
    as_of: Optional[date] = None,
    price_history: Any = None,
) -> CycleProjectionState:
    """Liczy pasma projekcji + położenie bieżącego cyklu względem nich."""
    warnings: list[str] = []
    cur = history.current

    drawdowns = [(c.label, c.drawdown_pct) for c in history.completed]
    dd_methods = extrapolate_next([d for _, d in drawdowns])
    dd_methods = {k: min(max(v, 0.0), 99.9) for k, v in dd_methods.items()}
    dd_band = Band(min(dd_methods.values()), max(dd_methods.values()), dd_methods)
    bottom_band = Band(
        cur.peak_usd * (1 - dd_band.high / 100.0),
        cur.peak_usd * (1 - dd_band.low / 100.0),
        {k: cur.peak_usd * (1 - v / 100.0) for k, v in dd_methods.items()},
    )

    # Pasmo szczytu = pasmo dna x pasmo mnożnika (najniższe x najniższe .. najwyższe x najwyższe).
    def _peak_bands(methods: dict[str, float]) -> tuple[Band, Band]:
        rise = Band(min(methods.values()), max(methods.values()), methods)
        return rise, Band(bottom_band.low * rise.low, bottom_band.high * rise.high,
                          {k: bottom_band.by_method[k] * m for k, m in methods.items()
                           if k in bottom_band.by_method})

    rises = rise_multiples(history)
    multiples = [m for _, m in rises]
    rise_band, next_peak = _peak_bands(extrapolate_multiples_share(multiples))
    rise_step, next_peak_step = _peak_bands(extrapolate_multiples_step(multiples))

    state = CycleProjectionState(
        history=history, drawdowns=drawdowns, rises=rises,
        drawdown_band=dd_band, bottom_band_usd=bottom_band,
        rise_band=rise_band, next_peak_band_usd=next_peak,
        rise_band_step=rise_step, next_peak_band_step_usd=next_peak_step, warnings=warnings,
    )

    ref = as_of or date.today()
    state.days_since_ath = (ref - cur.peak_date).days

    if current_price is not None and current_price > 0:
        state.current_price = float(current_price)
        state.current_drawdown_pct = (1 - current_price / cur.peak_usd) * 100.0
        if current_price > cur.peak_usd:
            warnings.append("Cena powyżej ATH z konfiguracji — zaktualizuj "
                            "current_cycle w data/cycle_history.json.")

    low = _low_since(price_history, cur.peak_date)
    if state.current_price is not None:
        low = state.current_price if low is None else min(low, state.current_price)
    if low is not None:
        state.low_so_far_usd = low
        state.max_drawdown_so_far_pct = (1 - low / cur.peak_usd) * 100.0
        dd = state.max_drawdown_so_far_pct
        state.position = ("above" if dd < dd_band.low
                          else "below" if dd > dd_band.high else "inside")
    return state


def position_text(state: CycleProjectionState) -> Optional[str]:
    """Opis położenia bieżącego cyklu względem pasma (opisowo, bez rekomendacji)."""
    if state.position is None or state.max_drawdown_so_far_pct is None:
        return None
    dd = state.max_drawdown_so_far_pct
    lo, hi = state.drawdown_band.low, state.drawdown_band.high
    if state.position == "above":
        return (f"Najgłębszy dotychczasowy spadek w tym cyklu (−{dd:.0f}%) jest płytszy niż "
                f"pasmo z ekstrapolacji (−{lo:.0f}% do −{hi:.0f}%).")
    if state.position == "inside":
        return (f"Najgłębszy dotychczasowy spadek w tym cyklu (−{dd:.0f}%) mieści się "
                f"w paśmie z ekstrapolacji (−{lo:.0f}% do −{hi:.0f}%).")
    return (f"Najgłębszy dotychczasowy spadek w tym cyklu (−{dd:.0f}%) jest już głębszy niż "
            f"pasmo z ekstrapolacji (−{lo:.0f}% do −{hi:.0f}%) — wzorzec malejących spadków "
            f"w tym cyklu się nie potwierdza.")


def next_peak_vs_ath_text(state: CycleProjectionState) -> Optional[str]:
    """Opis pasma kolejnego szczytu względem ATH bieżącego cyklu."""
    ath = state.history.current.peak_usd
    band = state.next_peak_band_usd
    if band.high < ath:
        return ("Całe pasmo kolejnego szczytu leży poniżej obecnego ATH — gdyby wzorzec "
                "malejących wzrostów się utrzymał, następny szczyt nie przebiłby ATH.")
    if band.low < ath:
        return "Pasmo kolejnego szczytu obejmuje poziom obecnego ATH."
    return (f"Całe pasmo kolejnego szczytu leży powyżej obecnego ATH; jego dolna krawędź "
            f"o {(band.low / ath - 1) * 100:.0f}%.")


def step_method_text(state: CycleProjectionState) -> str:
    """Porównanie z poprzednią metodą liczenia mnożnika (jawnie, obok nowego pasma)."""
    r, p = state.rise_band_step, state.next_peak_band_step_usd

    def _k(v: float) -> str:
        return f"{v / 1000:.0f}"

    return (f"Zmiana metody 2026-12-31: wcześniej zakładaliśmy, że mnożnik maleje o stały krok, "
            f"co dawało ×{r.low:.1f}–×{r.high:.1f} i szczyt {_k(p.low)}–{_k(p.high)} tys. USD. "
            f"Przedłużana dalej, tamta metoda schodzi poniżej ×1, czyli do „szczytu” niższego "
            f"niż dno. Teraz mnożnik maleje o stałą część. Obie metody pasują do tych samych "
            f"4 punktów, więc wynik zależy od tego założenia.")


# --------------------------------------------------------------------------- #
# Wzrosty dno -> szczyt w poprzednich cyklach (opis historii, bez projekcji)
# --------------------------------------------------------------------------- #
_DAYS_PER_MONTH = 365.25 / 12


@dataclass(frozen=True)
class RiseLeg:
    """Jeden wzrost: dno cyklu -> kolejny szczyt."""
    label: str
    bottom_date: date
    bottom_usd: float
    peak_date: date
    peak_usd: float

    @property
    def multiple(self) -> float:
        return self.peak_usd / self.bottom_usd

    @property
    def gain_pct(self) -> float:
        return (self.multiple - 1.0) * 100.0

    @property
    def days(self) -> int:
        return (self.peak_date - self.bottom_date).days

    @property
    def months(self) -> float:
        return self.days / _DAYS_PER_MONTH


def rise_legs(history: CycleHistory) -> list[RiseLeg]:
    """Wzrosty dno -> kolejny szczyt (ostatni: dno ostatniego cyklu -> ATH bieżący)."""
    peaks = list(history.completed[1:]) + [history.current]
    return [RiseLeg(f"{prev.bottom_date.year}–{nxt.peak_date.year}",
                    prev.bottom_date, prev.bottom_usd, nxt.peak_date, nxt.peak_usd)
            for prev, nxt in zip(history.completed, peaks)]


@dataclass
class RiseSummary:
    legs: list[RiseLeg]
    shrink_factors: list[float]          # ile razy mniejszy był każdy kolejny mnożnik
    months_last3: list[float]            # czas dno->szczyt w 3 ostatnich wzrostach
    rise_band: Optional[Band] = None     # pasmo z ekstrapolacji (z panelu projekcji)


def summarize_rises(history: CycleHistory, rise_band: Optional[Band] = None) -> RiseSummary:
    legs = rise_legs(history)
    shrink = [a.multiple / b.multiple for a, b in zip(legs, legs[1:])]
    return RiseSummary(legs, shrink, [l.months for l in legs[-3:]], rise_band)


def rise_conclusions(s: RiseSummary) -> list[str]:
    """Wnioski z historii wzrostów — opisowo, bez rekomendacji i bez ceny docelowej."""
    out: list[str] = []
    if s.legs:
        mult = ", ".join(f"×{l.multiple:.0f}" if l.multiple >= 10 else f"×{l.multiple:.1f}"
                         for l in s.legs)
        out.append(f"Mnożniki dno→szczyt w kolejnych cyklach: {mult}. Każdy był wyraźnie "
                   f"mniejszy od poprzedniego.")
    if s.shrink_factors:
        sf = ", ".join(f"{f:.1f}" for f in s.shrink_factors)
        out.append(f"Kolejny mnożnik był {sf} razy mniejszy od poprzedniego "
                   f"(ostatnio {s.shrink_factors[-1]:.1f} razy). Spadek jest systematyczny, "
                   f"ale jego tempo nie jest stałe.")
    if s.rise_band is not None:
        out.append(f"Przedłużenie tego wzorca o jeden cykl daje mnożnik ok. "
                   f"×{s.rise_band.low:.1f}–×{s.rise_band.high:.1f} od dna (metody jak w "
                   f"panelu projekcji powyżej).")
    if len(s.months_last3) >= 2:
        lo, hi = min(s.months_last3), max(s.months_last3)
        msg = (f"Czas od dna do szczytu był dużo stabilniejszy niż skala wzrostu: w "
               f"{len(s.months_last3)} ostatnich cyklach {lo:.0f}–{hi:.0f} miesięcy.")
        if len(s.legs) > len(s.months_last3):
            first = s.legs[0]
            msg += f" Najwcześniejszy ({first.label}) trwał {first.months:.0f} mies."
        out.append(msg)
    out.append("Dno bieżącego cyklu nie jest potwierdzone, więc baza, od której liczyć "
               "mnożnik, ani data startu tego zegara nie są znane.")
    return out
