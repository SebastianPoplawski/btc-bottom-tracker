# STATUS / Handover — BTC Bottom Tracker

> Plik przekazania stanu między czatami w Projekcie. **Stan na 2026-12-31: kroki 00–30
> w kodzie, 248 testów zielonych.** Dashboard działa w trybie LIVE na Streamlit Community
> Cloud: https://btc-bottom-tracker-n5nan3lmjyvhyhcwprxqer.streamlit.app/ — repo PUBLICZNE.
> Warstwa sprzedaży + makro (v13, kroki 13–19) działa na live od ~września 2026 (alerty
> licznika szczytu #5/#6). Cron `ingest-daily` codziennie dopisuje odczyt do BigQuery;
> od kroku 24 **MVRV Z i NUPL też liczą się same** (Coin Metrics), od kroku 26 przepływy
> ETF (SoSoValue — po dodaniu klucza `SOSOVALUE_API_KEY`). Ręcznie zostaje tylko
> ocena wielorybów (`whale_accumulating`) — świadomie, patrz krok 26.
> Architektura i instrukcje: README.md + docs/SETUP_GCP.md.
> Ostatnia aktualizacja: 2026-12-31.

---

## Gdzie jesteśmy

- [x] **00 — Architektura i setup** — ZROBIONE (fundamenty + pełny setup GCP na żywo).
- [x] **01 — Schemat danych** — ZROBIONE: DDL 3 tabel (`indicator_readings` native,
      `config_thresholds` + `dca_tranches` external/Sheets), moduł `src/warehouse/bigquery_client.py`
      (auth SA, ensure_dataset, upsert MERGE, read_history, read_config/dca), seed
      `data/seed_snapshot_2026-06-01.json` + CSV-y layoutu zakładek.
- [x] **02 — Ingestion (Sheets)** — ZROBIONE: `src/ingestion/sheets.py` (gspread; odczyt 3
      zakładek → DataFrame, walidacja, świeżość `assess_freshness`, mostek `build_reading_values`
      → `upsert_reading`). Layout: `docs/SHEETS_LAYOUT.md`.
- [x] **02-API — Ingestion (auto-fetch)** — ZROBIONE: `src/ingestion/price_binance.py`
      (cena spot Binance + 200W MA z tygodniowych zamknięć; fallback CoinGecko dla ceny),
      `src/ingestion/fear_greed_api.py` (alternative.me), `src/ingestion/run_ingest.py`
      (orkiestrator AUTO + ręczne z arkusza → `upsert_reading`). Dry-run zweryfikowany na żywo.
- [x] **03 — Logika sygnałów + Composite Bottom Score + werdykt** — ZROBIONE:
      `src/logic/composite.py` + `tests/test_signals.py` (**41 testów, wszystkie zielone**).
      Commit: `dba7fcb`. Szczegóły niżej.
- [x] **04 — UI Streamlit (jedna strona) + lekka logika DCA** — ZROBIONE:
      `app.py` (punkt wejścia, tylko UI), `src/config.py` (przełącznik demo/live),
      `src/ingestion/mock.py` (loader seeda), `src/logic/dca.py` (czysta logika DCA),
      `src/ui/components.py` + `src/ui/text_pl.py` (gauge, karty, wykresy, panel DCA),
      `tests/test_dca.py` (**16 testów**). Commit: `0878c3c`. Szczegóły niżej.
- [x] **05 — Wariant Dash** — ZROBIONE: `app_dash.py` (korzeń repo, obok app.py). Reużywa
      wspólnych warstw (config + composite.evaluate + dca.compute_dca_state + ingestion);
      z src/ui tylko `text_pl` (czysty), `components.py` NIE importowany. Commit: `d1342a2`.
- [x] **07 — 200W MA: fallback Kraken** — ZROBIONE: `src/ingestion/price_binance.py` —
      świece tygodniowe próbują Binance, a przy 451 (geoblok US / Streamlit Cloud) sięgają po
      Kraken; Binance pozostaje pierwszym źródłem lokalnie (EU). Commity: `4f9593f` (kod),
      `b9a81f8` (docs). Szczegóły w „Pułapki napotkane".
- [x] **08 — Computed `days_since_ath` + skrypt `add_reading.py`** — ZROBIONE:
      - `days_since_ath` liczony automatycznie z `ath_date` w `composite.derive_values`
        (= `reading_date` − `ath_date`; gdy brak `reading_date` → dziś). **Computed wygrywa
        z wpisem ręcznym; ręczny = fallback gdy `ath_date` puste** (seed z oboma null bez zmian).
      - `scripts/add_reading.py` — seamless dopisywanie/upsert tygodniowego odczytu do
        `indicator_readings` przez gspread (RAW — omija problem przecinka/locale; UPSERT po
        `reading_date`, bez duplikatów; pola AUTO `price_usd`/`ma_200w`/`fear_greed` zostają puste).
      - Commity: `011ff41` (kod: days_since_ath computed z ath_date), `00ff026` (docs:
        days_since_ath computed), `d03e6c7` (skrypt add_reading). **67 testów zielonych.**
      - **Pętla tygodniowa:** czat researchowy → `python scripts/add_reading.py --mvrv … --nupl …
        --ath-date …` (bez `--days-ath` — computed; `whale_accumulating` puste dopóki nie ma
        świeżego netflow z CryptoQuant) → wiersz w arkuszu → dashboard sam się odświeża.
- [x] **10 — Historia BQ włączona** — ZROBIONE: tabela `indicator_readings` jest tworzona
      **automatycznie** (idempotentnie) przy pierwszym zapisie — `bigquery_client.ensure_readings_table()`
      (kolumny 1:1 z `ddl.sql`, `CREATE TABLE IF NOT EXISTS`), wołane w `run_ingest.ingest_today`
      (gałąź zapisu, NIE dry-run) tuż obok `ensure_dataset()`. Świeże środowisko inicjalizuje się
      samo. Nowy `scripts/backfill_history.py` przepisuje istniejące odczyty z arkusza → BQ
      (MERGE = idempotentne; `--dry-run` podgląda; days_since_ath dolicza z ath_date jak ingest).
      Dzięki temu `read_history` przestaje zwracać 404 — **wykresy zasilane z `indicator_readings`**.
      Testy: `tests/test_backfill.py` (DDL + logika backfillu). **72 testy zielone.**
- [x] **11 — Composite v2: redundancja + stopniowy F&G + uczciwy gauge** — ZROBIONE:
      - **Stopniowy F&G włączony** w aplikacji: `composite.evaluate(..., graded_fng=True)` w `app.py`
        i `app_dash.py`. Wpływa tylko na `weighted_met`/`weighted_ratio`, **nie** na `count_met`.
      - **Wagi redundancji:** `mvrv_z_score` i `nupl` = **0.5** (liczą się łącznie jak jeden sygnał
        wyceny) — zmienione w demo/seed/CSV/DDL. **Config live jest w arkuszu** (`config_thresholds_ext`)
        — kod go NIE edytuje; wagę zmienia się tam. F&G zostaje 0.5.
      - **Gauge = wynik ważony** (uczciwy headline): `_gauge_fig` pokazuje `weighted_ratio*100` jako
        `%` (skala 0–100, strefy 0–34/34–67/67–100); `None` → 0 z adnotacją. Pod gauge podpis
        z twardym licznikiem `Twarde progi: count_met/count_active`. Werdykt: liczbę ważoną przejął
        gauge, w tekście zostało zdanie kontekstowe + nota metodologiczna.
      - Karta F&G: przy wkładzie częściowym (0<contribution<weight) chip „częściowy" zamiast „spełniony".
      - `APP_TAGLINE` → opis wyniku ważonego; `COMPOSITE_NOTE` (MVRV-Z+NUPL łącznie, F&G stopniowo).
      - **DCA nietknięte** (patrzy na `count_met`). Testy: fixture wag 0.5, all-six weighted 5.5→4.5,
        nowy test ułamkowego wkładu F&G; seed `count_met==1` bez zmian. **73 testy zielone.**
- [x] **12 — Automatyzacja: GitHub Actions cron** — ZROBIONE: `.github/workflows/ingest.yml`
      (`ingest-daily`) odpala `python src/ingestion/run_ingest.py` **codziennie 06:00 UTC** + ręcznie
      przez **workflow_dispatch**. Sekret klucza SA: **`GCP_SA_KEY`** w GitHub → Settings → Secrets
      and variables → Actions; zapisywany do pliku z env (`printf '%s' "$GCP_SA_KEY" > $RUNNER_TEMP/sa.json`,
      nie inline → nie trafia do logów), `GOOGLE_APPLICATION_CREDENTIALS` wskazuje ten plik (czytają go
      i `bigquery_client`, i `sheets`). Runner efemeryczny — klucz znika po jobie.
      - **Bezpieczeństwo (repo PUBLICZNE):** wyzwalacze tylko `schedule` + `workflow_dispatch` (BEZ
        `pull_request`), `permissions: contents: read`, `concurrency` bez równoległych przebiegów —
        sekret NIE wycieka do forków/PR.
      - **Obserwowalność:** `run_ingest.__main__` kończy `sys.exit(1)`, gdy zapis do BQ się nie powiódł
        (`rows_affected is None` = wyjątek w `upsert_reading`) — cron sygnalizuje awarię mailem, zamiast
        „cicho" przejść. Dry-run i udany zapis (0/1) → exit 0.
      - **Uwaga do logów:** z runnera US Binance zwraca **451** → cena spot i 200W MA idą z **Krakena**
        (fallback z kroków 07/09). To NORMALNE w logach CI, nie błąd. Python w CI = **3.13** (stabilne
        wheele dla przypiętych zależności; lokalnie 3.14).
      - **POTWIERDZONE NA ŻYWO (2026-06-29):** sekret `GCP_SA_KEY` dodany w GitHub (repo secret, Actions);
        pierwszy ręczny przebieg (`workflow_dispatch`) zakończył się **sukcesem (`rows_affected=1`)** —
        automat dopisuje dzienny odczyt do `indicator_readings` w BQ. Cron 06:00 UTC od teraz leci sam.
      - **Bezpieczeństwo — klucz SA w DWÓCH miejscach:** ten sam klucz jest teraz w Streamlit Cloud
        (Secrets) **oraz** w GitHub Secrets. Podwójne przechowywanie podnosi wagę **zwężenia ról SA**
        (patrz dług techniczny C — teraz priorytetowe).
- [x] **13 — Warstwa sprzedaży + makro: SCHEMAT DANYCH** — ZROBIONE (plan całości:
      `PLAN_SELL_SIDE.md` w Projekcie Claude; kroki 14–18 = logika, ingestion FRED,
      transze OUT, UI, docs):
      - **Kolumna `side` w config_thresholds** (`bottom`/`top`/`macro`; puste/nieznane →
        `bottom` — pełna kompatybilność wsteczna). Unikalność per (indicator, side) —
        ten sam wskaźnik może mieć próg dna I szczytu. `composite.filter_side(config, side)`
        + stałe `SIDE_BOTTOM/TOP/MACRO`; `evaluate` NIE zmieniony. app.py/app_dash.py
        filtrują `side=bottom` (widok top/macro dojdzie w kroku 17).
      - **Progi top (SKALIBROWANE pod malejące szczyty cykli, decyzja 2026-07-26):**
        MVRV Z > 5, NUPL > 0.7, ratio ≥ 2.5, F&G > 75 (graded 75→90 w kroku 14),
        `pi_cycle_crossed` is_true (computed w 14), `months_since_halving` between 12–18
        (computed z `halving_date` w 14). Makro (OSOBNY licznik risk-off, POZA frameworkiem):
        `fed_funds_delta_3m>0`, `dxy_delta_3m>0`, `m2_yoy<0`, `etf_flows_usd_7d<0`.
      - **Nowe kolumny `indicator_readings`** (nullable): `ma_111d`, `ma_350d`, `halving_date`,
        `fed_funds_rate`, `fed_funds_delta_3m`, `dxy_proxy`, `dxy_delta_3m`, `m2_yoy`,
        `etf_flows_usd_7d`. Migracja SAMOczynna: `ensure_readings_table()` woła teraz
        `ensure_schema_v13()` (`ALTER ... ADD COLUMN IF NOT EXISTS`) — cron nie wymaga
        ręcznych kroków. `read_history`/`read_config_thresholds` mają fallback na schemat
        sprzed v13 (deploy przed migracją NIE wywala live).
      - **`sell_tranches`** (lustro DCA; `allocation_pct` = % POZYCJI, `min_top_signals`):
        zakładka + external `sell_tranches_ext` (DDL), `sheets.read_sell` (tolerancyjne na
        brak zakładki), `bigquery_client.read_sell_tranches` (pusty DF gdy brak tabeli),
        `mock.sell_df`, seed z 5 pustymi transzami (progi wpisuje użytkownik — NIE zgadujemy).
      - **Skrypty:** `scripts/migrate_13.py` (external DDL + kolumny; `--dry-run`);
        `bootstrap_sheet.py` — nowa zakładka sell + **niedestrukcyjny upgrade v13**
        (`upgrade_config_tab`: dokłada kolumnę `side` i wiersze top/macro NIE ruszając
        ręcznych progów; `upgrade_readings_tab`: dokłada nagłówki nowych kolumn). Przy
        okazji NAPRAWIONY rozjazd: bootstrap miał wagi mvrv/nupl 1.0 sprzed kroku 11 → 0.5.
      - **Kolejność wdrożenia LIVE:** push → `python scripts/bootstrap_sheet.py` (arkusz) →
        `python scripts/migrate_13.py` (external DDL). Do czasu migracji live działa po
        staremu (fallbacki).
      - Seed: `halving_date=2024-04-20` (fakt publiczny), `expected_top_count=0`,
        `expected_macro_count=0`; `expected_composite_count=1` BEZ ZMIAN.
        Testy: `tests/test_schema_v13.py` (17 testów) + zaktualizowany `test_backfill`.
        **90 testów zielonych.**
- [x] **14 — Warstwa sprzedaży: LOGIKA (composite side-aware)** — ZROBIONE:
      - **Computed `pi_cycle_crossed`** w rejestrze `COMPUTED`: True gdy `ma_111d >= 2*ma_350d`,
        None gdy brak którejś MA (bool — operator `is_true`, jak whale).
      - **Computed `months_since_halving`** w `derive_values`: `(reading_date − halving_date)
        / 30.4375` — ten sam wzorzec co `days_since_ath` (halving wpisujesz RAZ). Brak
        `halving_date` → brak danych (met=None).
      - **`graded_greed`** (lustro graded F&G): 0 dla ≤75, liniowo 75→90, pełny ≥90.
        W `evaluate` KIERUNEK wybiera operator wiersza F&G: `lt/lte` → graded fear (dno),
        `gt/gte` → graded greed (szczyt) — evaluate pozostaje side-agnostyczny. Wpływa
        tylko na `weighted_*`, licznik binarny bez zmian.
      - **Werdykty side-aware:** `build_verdict(..., side=)` — teksty dna (jak dotąd,
        3-arg = kompatybilne wstecznie), szczytu („X z N warunków szczytu…") i makro
        („Otoczenie makro: X z N warunków risk-off…"). Bez „kup/sprzedaj" (test pilnuje).
      - **`evaluate_side(config, reading, side, graded_fng)`** — wejście dla UI (krok 17):
        filter_side + evaluate + właściwy werdykt w jednym.
      - Na seedzie: bottom 1/6 (bez zmian), top 0/6 (evaluable=2: F&G 23→False,
        months ~25.4→False — halving 2024-04-20 poza oknem 12–18; sygnał realnie na
        NASTĘPNY cykl), macro 0/4 (brak danych). Testy: `tests/test_topside.py` (18).
        **108 testów zielonych.**
- [x] **15 — Warstwa sprzedaży: INGESTION (dzienne MA + FRED)** — ZROBIONE:
      - **`price_binance.py`:** świece DZIENNE (Binance `1d` → fallback Kraken
        `interval=1440`, jak tygodniowe; Kraken daje ~720 świec — starcza na 350DMA).
        `_parse_kraken_ohlc` dostał parametr `period_seconds` (domyślnie tydzień —
        wstecznie kompatybilne). `PriceData` + `ma_111d`/`ma_350d`/`days_available`
        (nowe pola z domyślnymi). `get_price_and_ma()` liczy 111/350DMA z dziennych.
      - **NOWY `src/ingestion/fred_api.py`:** DFF (stopa Fed + delta ~3M), DTWEXBGS
        (broad dollar index + delta ~3M; klasycznego DXY nie ma na FRED), M2SL (YoY %).
        Czysta logika (`value_on_or_before` — odporna na luki weekend/miesiąc,
        `compute_delta`, `compute_yoy_pct`) testowalna bez sieci. Klucz:
        `st.secrets["FRED_API_KEY"]` / env; **bez klucza łagodna degradacja**
        (pola puste + warning z linkiem do rejestracji). Awaria jednej serii nie
        blokuje pozostałych (osobne try per seria).
      - **`run_ingest.py`:** `_AUTO_FIELDS` + ma_111d/ma_350d/makro; makro w try —
        NIGDY nie wywala ingestu. `etf_flows_usd_7d`/`halving_date` idą ścieżką
        ręczną z arkusza (UPSERT_FIELDS z kroku 13).
      - **CI/sekrety:** `ingest.yml` przekazuje `FRED_API_KEY` z GitHub Secrets
        (pusty sekret = ingest działa, makro puste); `secrets.toml.example` +
        wpis FRED_API_KEY. **ZROBIONE:** klucz FRED ustawiony lokalnie, w Streamlit
        Cloud Secrets i w GitHub Secrets (`FRED_API_KEY`).
      - **Uwaga sandbox:** w środowisku dev Claude sieć do Binance/Kraken/FRED jest
        blokowana (proxy) — łańcuch fallbacków zweryfikowany jako łagodna degradacja;
        realny fetch zweryfikować lokalnie: `BTT_DRY_RUN=1 python src/ingestion/run_ingest.py`.
      - Testy: `tests/test_fred.py` (11) + rozszerzony `test_price.py` (4 nowe).
        **123 testy zielone.**
- [x] **16 — Warstwa sprzedaży: `exit_plan.py` (transze OUT)** — ZROBIONE:
      - **NOWY `src/logic/exit_plan.py`** — CZYSTA logika (zero I/O), lustro `dca.py`
        z odwróconymi kierunkami: `price_reached` = cena **≥** progu (wzrost do progu),
        `signals_ok` = `top_count_met ≥ min_top_signals` (licznik SZCZYTU z
        `evaluate_side(..., side=top)`), `next_trigger` = NAJNIŻSZY nieosiągnięty
        próg pending (najbliższy W GÓRĘ). Alokacje w **% POZYCJI BTC** (`allocation_pct`),
        agregaty: total/executed/pending w %, warning gdy suma > 100%.
      - `conditions_met` tylko dla pending + cena + (sygnały OK lub brak bramki);
        bramka z nieznanym licznikiem = NIE gotowa (bezpieczny default). Etykiety PL
        opisowe, bez „kup/sprzedaj" (test pilnuje); pusty próg ceny → czytelna
        etykieta „uzupełnij plan w arkuszu" (seed ma puste progi — nie zgadujemy).
      - Testy: `tests/test_exit_plan.py` (15). **138 testów zielonych.**
- [x] **17 — Warstwa sprzedaży: UI Streamlit** — ZROBIONE:
      - **Układ (jedna strona, scroll):** nagłówek → **dwa zegary obok siebie**
        (🟢 „Dno — okno zakupu" | 🔴 „Szczyt — okno wyjścia"; oba = wynik ważony 0–100%,
        twardy licznik w podpisie, werdykt pod zegarem) → karty dna (jak dotąd) →
        **karty szczytu** → **panel makro risk-off** (4 karty + werdykt „Otoczenie
        makro…") → JEDNO pole ceny dla obu planów → panel DCA → **panel transz
        sprzedaży** → wykresy → uwagi → disclaimer.
      - `components.py`: `dual_composite_summary` (+`_gauge_column` z unikalnym `key`),
        `indicator_grid` sparametryzowany (title/threshold_prefix/help_map — wywołanie
        bez argumentów = strona dna, zero regresji), `macro_panel`, `exit_panel`
        (lustro dca_panel; % pozycji, „najbliższy próg w górę"). Wykresy: + Pi Cycle
        (cena vs 111DMA vs 2×350DMA — 2×350 liczone TYLKO do wykresu) i makro FRED.
      - `text_pl.py`: sekcje/tytuły zegarów, `COMPOSITE_NOTE_TOP`, `MACRO_NOTE`,
        `INDICATOR_HELP_TOP/MACRO`, formaty wartości (months „X.X mies.", pi_cycle
        TAK/NIE, delty ±, m2 % r/r, ETF ±$).
      - `app.py`: trzy `evaluate_side` (bottom/top/macro), `sell_df` w demo
        (`mock.sell_df`) i live (`bundle.sell`); live dociąga też ma_111d/ma_350d
        + makro FRED do bieżącego odczytu; `exit_plan.compute_exit_state` bramkowany
        licznikiem SZCZYTU. `_DEFAULT_COLS` read_history + kolumny makro (wykresy).
      - **Zweryfikowane renderem headless Chromium (demo):** wszystkie sekcje obecne,
        zero traceback; wartości zgodne z seedem (dno 4.4%/1z6, szczyt 0%/0z6,
        „Czas od halvingu 25.4 mies." = niespełniony, makro 0/4 brak danych).
      - **Dash (`app_dash.py`) celowo zostaje bottom-only** (filter_side z kroku 13) —
        parytet wariantu Dash poza zakresem 13–18; nie blokuje deployu (Streamlit only).
      - **138 testów zielonych** (UI bez nowych testów jednostkowych — smoke renderem).
- [x] **19 — `add_reading.py` v13 (pętla tygodniowa)** — ZROBIONE (luka wykryta po
      wdrożeniu: skrypt nie znał pól v13, a `halving_date` z nowego wiersza „gasił"
      licznik halvingu):
      - Nowe flagi: **`--halving-date`** (→ `halving_date`), **`--etf-flows`**
        (→ `etf_flows_usd_7d`; przecinek dziesiętny normalizowany). `AUTO_FIELDS`
        rozszerzone o MA Pi Cycle i makro FRED (ostrzeżenie przy próbie ręcznego wpisu).
      - **Auto-przenoszenie dat cyklu:** przy DOPISYWANIU nowego wiersza puste
        `ath_date`/`halving_date` kopiują się z NAJNOWSZEGO istniejącego wiersza
        (po dacie, nie po pozycji). Jawna wartość > przeniesiona > pusta. Wyłączenie:
        `--no-carry`. Przy AKTUALIZACJI istniejącego wiersza nic nie jest przenoszone.
      - Refaktor: logika wiersza w czystej funkcji `plan_row(header, values, provided,
        carry)` — testowalna bez sieci. Testy: `tests/test_add_reading.py` (10).
        **148 testów zielonych.**
      - **Pętla tygodniowa bez zmian w składni** — daty cyklu jadą teraz same:
        `python scripts/add_reading.py --mvrv … --nupl … [--whale TRUE/FALSE]
        [--etf-flows -230000000]`.
- [x] **20 — ALERTY (Issue → mail) z dziennego crona** — ZROBIONE:
      - **Mechanizm bez SMTP i bez nowych sekretów:** po udanym ingeście cron odpala
        `scripts/check_alerts.py`, który porównuje DZISIEJSZY odczyt z POPRZEDNIM
        (oba z BQ, liczone AKTUALNYM configiem — stateless, zmiana progu nie generuje
        fałszywego alertu) i przy zmianie tworzy **GitHub Issue** przez wbudowany
        `GITHUB_TOKEN` (`permissions: issues: write` w ingest.yml) — GitHub sam wysyła
        maila o nowym issue. Repo publiczne → issue też publiczne (tylko liczniki/ceny
        rynkowe, zero danych o pozycjach).
      - **Alarmowane:** zmiana licznika DNA (góra i dół), zmiana licznika SZCZYTU,
        NOWE „gotowe" transze DCA/sprzedaży (znikanie z ready — celowo cisza).
        Makro celowo POZA alertami (kontekst ≠ sygnał). Pierwszy przebieg / <2 odczyty
        → cisza. Treść issue: opisowa PL + disclaimer + link do dashboardu.
      - **Best-effort:** check_alerts ZAWSZE kończy exit 0 (błąd BQ/GitHub API =
        log, nie porażka crona) — obserwowalność ingestu zostaje na run_ingest.
      - `src/logic/alerts.py` — czysta logika (snapshot przez te same evaluate_side/
        compute_dca_state/compute_exit_state co UI — alert nie rozjedzie się z
        dashboardem); `scripts/check_alerts.py` — glue BQ + GitHub API (`--dry-run`).
      - Testy: `tests/test_alerts.py` (13). **161 testów zielonych.**
      - **Uwaga:** mail przyjdzie, jeśli obserwujesz własne repo (Watch → All activity
        lub Custom+Issues — domyślne dla właściciela) i masz włączone powiadomienia
        e-mail dla Issues w github.com/settings/notifications.
- [x] **21 — Zegar F&G + F&G na wykresie ceny** — ZROBIONE (commit `c34e87d`, 2026-09-09):
      `fng_gauge_fig` w karcie Fear & Greed (`indicator_grid(fng_gauge=True)`) oraz wykres
      łączony „Cena vs 200W MA + Fear & Greed" (F&G na prawej osi 0–100, pasmo < 25 tłem,
      `connectgaps=False`). Osobny wykres F&G usunięty.
      - **21b (2026-12-06):** wrześniowe poprawki, które zostały tylko na starym dysku,
        odtworzone od nowa na main: zegar F&G w nagłówku jako trzecia kolumna
        (`dual_composite_summary`, proporcje `[0.4, 0.4, 0.2]`), cienki biały pasek (0.18),
        mocniejsze pasma (0.75/0.40), znacznik progu width 5, marginesy 40 px. Karta F&G
        wróciła do postaci bez zegara (`fng_gauge` usunięty z `indicator_grid`); wykres
        Pi Cycle przeniesiony do prawej kolumny. **Decyzja:** wartość i próg zegara pochodzą
        z wiersza `fear_greed` wyniku DNA (`_find_indicator`) — gdy go brak w configu,
        zegar pokazuje „brak danych" i próg 25. Stare niezacommitowane zmiany na starym
        laptopie są nieaktualne — przed `git pull` tam: `git checkout -- app.py src/ui/components.py`.
- [x] **22 — Uzupełnianie luk w historii (backfill)** — ZROBIONE (2026-12-06):
      - **Po co:** cron stał od 2026-11-08 do 2026-12-05 (patrz „Pułapki" — auto-wyłączenie
        po 60 dniach), więc w `indicator_readings` powstała dziura i wykresy się urywały.
      - `src/ingestion/gap_backfill.py` — wyznacza brakujące dni w zakresie i odtwarza je
        z HISTORII tych samych źródeł co cron: `price_usd` = dzienne zamknięcie
        (Binance → Kraken), `ma_200w`/`ma_111d`/`ma_350d` liczone „na dany dzień”
        (tylko z zamknięć znanych do tego dnia), `fear_greed` z historii alternative.me
        (`fear_greed_api.fetch_fear_greed_history`), makro FRED po dacie obserwacji.
      - **Wskaźniki ręczne NIE są uzupełniane** (MVRV-Z, NUPL, wieloryby, ETF) — w tych
        dniach nikt ich nie odczytał, więc zostają NULL (na wykresie dziura, nie płaska
        linia). Każdy wiersz ma `notes` z dopiskiem „backfill luki”.
      - **Zapis insert-only:** `bigquery_client.insert_reading_if_absent` (MERGE bez gałęzi
        UPDATE) + `read_reading_dates`. Istniejących wierszy nie da się nadpisać; powtórne
        uruchomienie jest bezpieczne. Dzisiejszy dzień nigdy nie jest uzupełniany.
      - **Uruchamianie:** workflow `backfill-gap` (`.github/workflows/backfill-gap.yml`,
        tylko `workflow_dispatch`, domyślnie `dry_run`; własna grupa `concurrency`)
        albo lokalnie `python scripts/backfill_gap.py [--start … --end …]
        [--dry-run]`. Domyślny zakres: 60 dni wstecz do wczoraj.
      - **Znane uproszczenia:** cena backfillu to zamknięcie dnia (cron zapisuje spot
        z godziny przebiegu); makro dobierane po dacie obserwacji, nie publikacji (M2).
      - Testy: `tests/test_gap_backfill.py` (20). **181 testów zielonych.**
      - **WYKONANE NA ŻYWO (2026-12-06):** po scaleniu PR #7 workflow `backfill-gap`
        uruchomiony trzy razy: podgląd (26 brakujących dni, 2026-11-09 → 2026-12-04;
        Binance 451 → Kraken, FRED dostępny), zapis (**wstawiono 26 z 26**), kontrolny
        podgląd (**0 brakujących dni**). Wartości podglądu zgodne z dashboardem sprzed
        luki (cena ~75k i F&G 29 na 9.11, 200W MA ~67.9k, 111DMA ~76.1k, 350DMA ~75.7k).
- [x] **23 — Baner „automat stoi” (świeżość historii)** — ZROBIONE (2026-12-06):
      - **Po co:** nagłówek pokazywał tylko wiek wpisu RĘCZNEGO; przestój crona (krok 22)
        przez 4 tygodnie nie był nigdzie widoczny. Decyzja użytkownika: zamiast
        automatycznego keepalive (niezgodny z zasadami GitHuba) — widoczny alarm.
      - `src/logic/pipeline_health.py` — czysta logika: `assess_auto_freshness` bierze
        najnowszy `reading_date` z historii BQ i porównuje z dziś (UTC, jak cron).
        Próg: **ponad 2 dni** (`AUTO_STALE_AFTER_DAYS`) — toleruje jeden pominięty przebieg.
      - `app.py` → `_auto_stale_banner`: `st.warning` tuż pod nagłówkiem z datą ostatniego
        wiersza i linkiem do workflow (`text_pl.auto_stale_message`, link nadpisywalny
        przez env `BTT_ACTIONS_URL`). Tylko LIVE; gdy BigQuery jest niedostępne, baner
        milczy (to osobny wpis w „Uwagach” — `history_ok` w danych z `_load_live`).
        Pusta historia = też baner.
      - **Nie zrobione:** wariant Dash (`app_dash.py`) nie ma banera.
      - Testy: `tests/test_pipeline_health.py` (10). **191 testów zielonych.** Render
        sprawdzony przez Streamlit AppTest na prawdziwym `app.py` z podmienionymi źródłami
        (demo, świeża historia, 2 i 3 dni, 27 dni, pusta historia, błąd BQ).
- [x] **24 — MVRV Z + NUPL automatycznie (Coin Metrics)** — ZROBIONE (2026-12-06):
      - **Po co:** cotygodniowy ręczny odczyt (bitbo) był wąskim gardłem — od czerwca do
        grudnia nikt go nie zrobił, a cron przepisywał tę samą wartość codziennie.
      - `src/ingestion/onchain_coinmetrics.py` — Coin Metrics Community API (darmowe, bez
        klucza, limit 10 zapytań / 6 s): `CapMrktCurUSD` + `CapMVRVCur`, cała historia
        dzienna od 2010-07-18 w jednym zapytaniu (cache 6 h w Streamlicie).
        **NUPL = 1 − 1/MVRV**; **MVRV Z = (MC − RC) / std(MC)**, std z całej historii do
        dnia odczytu (populacyjne) — wzór lookintobitcoin/bitbo, pod który skalibrowany
        jest próg Z < 0. Coin Metrics publikuje z ~1-dniowym opóźnieniem (wartość = wczoraj).
      - `run_ingest` i `app.py` (live): **auto wygrywa**, wpis z arkusza = fallback, gdy
        API nie odpowie. `add_reading.py --mvrv/--nupl` zostaje jako fallback.
      - **Licencja CC BY-NC 4.0** (użytek niekomercyjny, wymagane przypisanie) — podpis
        `T.ONCHAIN_ATTRIBUTION` w stopce live.
      - **Sprawdzone:** odpowiedź API na żywo (2026-12-05: MVRV 0.827 → NUPL −0.209; bitbo
        pokazywało −0.20). **Do potwierdzenia po pierwszym cronie:** MVRV Z vs bitbo
        (−0.27 na 2026-12-06) — sandbox Claude nie dociąga pełnej historii (proxy).
      - Nie zrobione: backfill historycznych MVRV Z/NUPL w BQ (dziury czerwiec–grudzień
        zostają; `mvrv_z_on(series, target)` jest gotowe pod backfill bez zaglądania w przyszłość).
      - Testy: `tests/test_onchain.py` (13).
- [x] **25 — Alerty: automatyczne zamykanie zastąpionego alertu** — ZROBIONE (2026-12-06):
      `issue_payload` dopisuje znacznik `AUTO_CLOSE_MARKER`; po utworzeniu nowego alertu
      `check_alerts` zamyka starsze otwarte alerty ze znacznikiem (komentarz „Zastąpiony
      nowszym alertem #N"). Alerty sprzed kroku 25 (#1–#6, #9) nie mają znacznika i zostają
      — o ich zamknięciu decyduje właściciel. Best-effort, nigdy nie wali crona.
      Testy: 3 nowe w `test_alerts.py`. **207 testów zielonych.**
- [x] **26 — Przepływy ETF automatycznie (SoSoValue) + decyzja ws. wielorybów** — ZROBIONE
      w kodzie (2026-12-06); **działa dopiero po dodaniu klucza**:
      - `src/ingestion/etf_flows_api.py` — SoSoValue OpenAPI
        `GET /openapi/v1/etfs/summary-history?symbol=BTC&country_code=US`, nagłówek
        `x-soso-api-key`. `etf_flows_usd_7d` = suma `total_net_inflow` z sesji w oknie
        7 dni kalendarzowych kończącym się na ostatnim dostępnym dniu. Parser toleruje
        gołą listę (jak w dokumentacji) i opakowanie `{data: [...]}`.
      - `run_ingest` + `app.py` (live): auto wygrywa, arkusz = fallback. **Bez klucza**
        łagodna degradacja (warning, wartość z arkusza) — jak FRED.
      - **Do zrobienia ręcznie:** klucz z https://sosovalue.com/developer/dashboard
        („Apply your Key", wniosek zatwierdzany ręcznie; wg dokumentacji limit 100 tys.
        zapytań/mies., 20/min) → GitHub Secret `SOSOVALUE_API_KEY` + Streamlit Cloud
        Secrets. Pricing nieopisany w dokumentacji — jeśli klucz okaże się płatny,
        zostaje wpis ręczny.
      - **Niesprawdzone na żywo** (brak klucza) — format odpowiedzi wzięty z dokumentacji;
        pierwszy przebieg z kluczem trzeba obejrzeć w logu `ingest-daily`.
      - **Wieloryby — świadomie NIE automatyzowane.** Coin Metrics Community nie ma metryk
        podaży dużych adresów (brak `SplyAdrBal*`); dostępne są tylko przepływy giełdowe
        (`FlowInExNtv`/`FlowOutExNtv`, `SplyExNtv`). Odpływ z giełd ≠ akumulacja wielorybów
        (to też ruchy ETF/custodianów, zmiany portfeli giełd), a `whale_accumulating` jest
        oceną jakościową — proxy z flow dawałoby fałszywą pewność. Zostaje ręczna flaga.
      - Testy: `tests/test_etf_flows.py` (11). **218 testów zielonych.**
      - **WERYFIKACJA NA ŻYWO (2026-12-06, ręczny `ingest-daily` po dodaniu klucza):**
        ETF 7d −1.80 mld USD, MVRV Z −0.29 (bitbo −0.27), NUPL −0.209 — wszystko z API.
- [x] **27 — Alerty transz: plany z arkusza** — ZROBIONE (2026-12-06):
      - **Problem:** w BigQuery nie istnieje external `dca_tranches_ext`, więc
        `check_alerts` po cichu pomijał alerty o „gotowych" transzach DCA (log:
        `404 … dca_tranches_ext was not found`). Dashboard działał, bo czyta arkusz.
      - **Fix:** `check_alerts._load_plans()` czyta plany DCA i sprzedaży NAJPIERW
        z arkusza (gspread — to samo źródło co dashboard), BQ external = fallback.
        Nie trzeba odtwarzać tabel external.
      - Testy: `tests/test_check_alerts_plans.py` (3). **221 testów zielonych.**
- [x] **28 — Panel „Projekcja cykliczna" (kontekst)** — ZROBIONE (2026-12-06):
      - Dane cykli: `data/cycle_history.json` (szczyty/dna 2011, 2013–15, 2017–18, 2021–22
        + ATH bieżącego cyklu $126 210 z 6.10.2025; ekstrema dzienne, zaokrąglone).
        **Nowy ATH = edycja `current_cycle` w tym pliku** (przy cenie > ATH panel ostrzega).
      - Logika: `src/logic/cycle_projection.py` (czysta). Spadki szczyt→dno (−93.7/−86.9/
        −84.2/−77.6%) i mnożniki dno→szczyt (×579/×130/×22/×8.2, w log10) ekstrapolowane
        o 1 krok 4 metodami (trend liniowy: wszystkie / ostatnie 3, średnia zmiana, ostatnia
        zmiana); pasmo = min..max. Pasmo szczytu = pasmo dna × pasmo mnożnika.
      - Wynik (2026-12-06): spadek −70.9…−73.6% → dno ~$33.4K–36.7K; kolejny szczyt
        ~$53K–110K (całe pasmo < obecnego ATH). Najniżej w cyklu = min ceny dziennej z historii
        BQ od ATH (lub cena bieżąca).
      - UI: `components.cycle_projection_panel` pod planem wyjścia; opisowo, bez języka
        kup/sprzedaj, z notą „ekstrapolacja z 4 punktów, nie prognoza". **Nie wchodzi do
        composite dna/szczytu.** Wariant Dash (`app_dash.py`) bez tego panelu.
      - Testy: `tests/test_cycle_projection.py` (17). **238 testów zielonych.**
- [x] **29 — Panel „Wzrosty od dna do szczytu w poprzednich cyklach"** — ZROBIONE (2026-12-08):
      - Pod panelem projekcji (ten sam `try` w `app.py`), te same dane `data/cycle_history.json`.
      - Logika: `cycle_projection.rise_legs / summarize_rises / rise_conclusions` (czyste).
        Tabela: dno (data, cena) → szczyt, mnożnik, wzrost %, czas (mies./dni):
        ×579 (25 mies.), ×130 (35), ×22 (35), ×8.2 (34). Wnioski: każdy mnożnik 4.5/5.9/2.7×
        mniejszy od poprzedniego; pasmo z ekstrapolacji = `rise_band` panelu projekcji
        (×1.6–×3.0, bez osobnego liczenia); czas dno→szczyt stabilny ~35 mies.; dno bieżącego
        cyklu niepotwierdzone, więc baza mnożnika nieznana. Źródło z `_meta.zrodlo` w podpisie.
      - Opis historii, nie prognoza; nie zmienia progów ani checklisty dna.
      - Testy: +3 w `tests/test_cycle_projection.py`. **242 testy zielone.**
- [x] **30 — Zmiana liczenia pasma kolejnego szczytu** — ZROBIONE (2026-12-31, prośba Sebastiana):
      - Mnożnik dno→szczyt maleje teraz o stałą CZĘŚĆ (ekstrapolacja log10(log10 m)), nie o stały
        KROK (log10 m, kroki 28–29). Powód: stały krok przedłużony o 1–2 cykle daje mnożnik < 1,
        czyli „szczyt" poniżej dna. Baza (pasmo dna) i 4 metody bez zmian.
      - Wynik: ×3.9–×4.3 → ~130–159 tys. USD; stara metoda ×1.6–×3.0 → 53–110 tys. (zostaje
        w panelu jako porównanie: `step_method_text`, pola `*_step`).
      - Zmiana zrobiona PO zobaczeniu wyniku, więc jest opisana w panelu. Sprawdzian wsteczny
        niejednoznaczny: szczyt 2025 (×8.2) trafia nowa (×7.2–9.3), stara daje ×3.8–4.5;
        szczyt 2021 (×22) bliżej starej (×29) niż nowej (×41). Dopasowanie R² prawie równe.
      - Kontekst jak dotąd: poza composite, bez wpływu na progi i checklistę.
        To samo założenie co `fixed_share` w macro-technical-filter.
      - Testy: +4 (`tests/test_cycle_projection.py`). **248 testów zielonych.**

---

## Krok 03 — co dokładnie powstało (źródło prawdy = kod w repo)

**`src/logic/composite.py`** — CZYSTA logika, zero I/O (nie importuje BigQuery/Streamlita/sieci).
- `evaluate(config, reading, graded_fng=False) -> CompositeResult` — główne wejście.
  - `config`: DataFrame **lub** list[dict] (kolumny: indicator, operator, threshold_value,
    threshold_value2, weight, active, description). Akceptuje wynik `read_config_thresholds()`
    (BQ) i `sheets.read_config`.
  - `reading`: Mapping / pandas.Series / dict / **1-wierszowy DataFrame**. Pasuje pod
    `sheets.latest_reading(...)` i `build_reading_values(...)`.
- `derive_values(reading)` — wartości testowalne: bezpośrednie z kolumn `indicator_readings`
  + **computed**. `price_to_200w_ratio = price_usd / ma_200w` liczone przez rejestr `COMPUTED`
  (dodanie nowego computed = jedna linia, bez ruszania reszty).
- `apply_operator(value, op, t1, t2)` — operatory `lt/lte/gt/gte/eq/is_true/between`
  (+ `is_false` defensywnie). Bool celowo **nie** przechodzi przez operatory liczbowe
  (whale nie da się przypadkiem porównać `>`). Brak danych/progu/nieznany operator → `met=None`.
- `graded_fear_greed(value)` — **hak** na wkład stopniowy F&G (pełny <10, liniowo 10–25,
  zero ≥25). Domyślnie NIEUŻYWANY; włącza go `evaluate(..., graded_fng=True)`.
- `build_verdict(...)` — opisowy werdykt PL (bez „kup/sprzedaj"), z liczbą brakujących danych.
- `CompositeResult` (pola): `count_met`, `count_active`, `count_evaluable`,
  `weighted_met`, `weighted_total`, `weighted_ratio`, `indicators[IndicatorResult]`,
  `verdict`, `warnings`, `as_of`, `disclaimer` (= stała `DISCLAIMER`).
- `results_to_dataframe(result)` — tabela wskaźników pod UI (gotowe pod krok 04).
- `LABELS` — czytelne PL etykiety wskaźników do UI.

**`tests/test_signals.py`** — 41 testów (operatory + granice, computed ratio, brak danych,
seed 2026-06-01, ważony score, granica F&G <25, hak graded, pełne dno 6/6, aktywność/wagi,
werdykt, pandas Series/DataFrame, locale). Uruchom: `python -m pytest tests/ -q`.

**Walidacja na seedzie 2026-06-01:** `count_met=1`, `count_evaluable=2` (F&G met + whale=False),
ważony `0.5/1.5` → dokładnie `expected_composite_count=1`.

---

## Decyzje kroku 03 (rozstrzygnięte — nie zmieniać bez powodu)

1. **Wkład do composite = binarnie wg configu + hak na stopniowy F&G (domyślnie OFF).**
   Licznik „ile z 6" jest CAŁKOWITY (spełniony = +1, niezależnie od wagi) → spójne z seedem
   `expected_composite_count=1`. Wagi wchodzą TYLKO do `weighted_*`. Tryb graded modyfikuje
   wyłącznie wkład ważony F&G, licznik zostaje binarny (test to pilnuje).
2. **„Okno zakupu" = OBA:** werdykt opisowy na liczniku `count_met`, ważony `weighted_ratio`
   jako niuans obok.
3. **`price_to_200w_ratio` = COMPUTED** (`price_usd/ma_200w`), nie kolumna w `indicator_readings`
   (zgodnie z DDL — tabela trzyma surowe odczyty, sygnały liczy Python).

---

## Decyzje kroku 04 (rozstrzygnięte — nie zmieniać bez powodu)

1. **Układ = jedna strona (scroll):** nagłówek z werdyktem + gauge → grid kart wskaźników →
   wykresy → panel DCA. Gauge oparty na liczniku `count_met/count_active`, `weighted_ratio`
   jako podtekst (zgodnie z decyzją 03: werdykt na liczniku, score jako niuans).
2. **Świeżość danych** przez `sheets.assess_freshness`; gdy wskaźnik `met=None` → karta
   „brak danych", composite **się NIE zeruje** (brak danych ≠ sygnał niespełniony).
3. **Live degraduje się łagodnie:** każde źródło (Sheets / Binance / F&G / BQ) w osobnym `try` —
   awaria jednego nie wywala całego UI. **Tryb demo nie importuje `google`/`gspread`**
   (czysty seed, zero zależności sieciowych/chmurowych).
4. **DCA — cena ręczna w UI** (`st.number_input`), bo seed ma `price_usd=null` — nie zgadujemy
   rynku. Logika `dca.py` jest czysta i opisowa (`price_reached` / `signals_ok` /
   `conditions_met`), bez „kup/sprzedaj".

---

## Decyzje zablokowane (z poprzednich kroków)

- **Hurtownia = Google BigQuery** (NIE Snowflake). Dataset `btc_tracker`, EU.
- **Tabele:** `indicator_readings` = NATIVE (upsert MERGE po dacie); `config_thresholds`
  + `dca_tranches` = EXTERNAL na Google Sheets. Env: `CONFIG_TABLE=config_thresholds_ext`,
  `DCA_TABLE=dca_tranches_ext`.
- **Scope SA:** `auth/bigquery` + `auth/drive` (full, nie readonly).
- **Whale:** sygnał dna = ręczna flaga `whale_accumulating` (operator `is_true`, NADRZĘDNA).
  `whale_ratio` tylko referencyjnie (orient. < 0.85), wpis ręczny przez Sheets.
- **Fear & Greed próg = `< 25`** (pasmo Extreme Fear alternative.me 0–24), **waga 0.5**.
- **Cena BTC / 200W MA:** Binance public API (bez klucza); CoinGecko fallback tylko dla ceny
  spot (dla 200W MA brak darmowego fallbacku — wtedy ma_200w=None + ostrzeżenie).
- **Zależności:** `pandas` ODPIĘTY (Streamlit 1.55.0 wymaga `pandas<3`; pip dobiera 2.3.x cp314).
  `requirements.lock.txt` zacommitowany.
- **Python 3.14**, Windows. Hosting docelowy = Streamlit Community Cloud z repo GitHub.
- **Tryby:** `APP_MODE=demo` (mock+seed) / `live` (BigQuery+Sheets); `BTT_DRY_RUN=1` dla ingestu.

---

## Repo / workflow

- **Repo GitHub: `github.com/SebastianPoplawski/btc-bottom-tracker` — PUBLICZNE (zmienione z prywatnego, by Streamlit Community Cloud widział repo; darmowy
  Community Cloud nie dawał dostępu do prywatnego repo). Historia zweryfikowana — brak
  realnych sekretów (tylko atrapy w secrets.toml.example); `.gitignore` blokuje klucze.** Źródło prawdy.
  Commity: `a6732e3` (00–02), `6625fb4` (02-API), `dba7fcb` (03), `11f1e68` (docs/hash 03),
  `0878c3c` (04).
- **Lokalnie:** `C:\Users\sebastian.poplawski\Projects\BTC Bottom Tracker`, venv `.venv`,
  Windows + PowerShell. Push przez **Claude Code** (lokalny git + `gh`).
- **git config:** `user.name="Sebastian Poplawski"`, `user.email="poplawski.sebastian94@gmail.com"`.
- **Struktura repo (po 04):**
  ```
  app.py                              (04 — punkt wejścia Streamlit, tylko UI)
  src/config.py                       (04 — przełącznik demo/live)
  src/warehouse/bigquery_client.py
  src/warehouse/ddl.sql
  src/ingestion/sheets.py
  src/ingestion/price_binance.py
  src/ingestion/fear_greed_api.py
  src/ingestion/run_ingest.py
  src/ingestion/mock.py               (04 — loader seeda dla trybu demo)
  src/logic/composite.py              (03)
  src/logic/dca.py                    (04 — czysta logika DCA)
  src/ui/components.py                (04 — gauge, karty, wykresy, panel DCA)
  src/ui/text_pl.py                   (04 — polskie napisy UI)
  data/  seed + 2 CSV
  docs/  SETUP_GCP, SETUP_GITHUB, SHEETS_LAYOUT, STATUS
  tests/test_signals.py               (03)
  tests/test_dca.py                   (04 — 16 testów)
  .streamlit/  config.toml, secrets.toml.example
  ```
- **Konektor GitHub w Claude:** dociąganie plików repo przez „+". Claude nie przegląda repo sam;
  push robi Claude Code lokalnie.

---

## Krok 05 — Dash (rozstrzygnięte)

1. **Zakres:** pełniejsza parzystość niż goły szkielet — header (cena/tryb/świeżość),
   gauge `count_met/count_active` + werdykt, 6 kart wskaźników, wykresy (cena vs 200W MA,
   MVRV/NUPL, F&G, whale_ratio ref.), panel DCA z polem ceny (seed ma price_usd=null),
   przycisk „Odśwież dane", stały disclaimer. UI po polsku.
2. **Współdzielenie warstw:** ścieżka ładowania danych 1:1 z app.py (_load_demo/_load_live).
   Z `src/ui/` reużyty TYLKO `text_pl` (bez Streamlita); `components.py` NIE importowany.
   Prosty cache: klik „Odśwież" przeładowuje dane, zmiana ceny korzysta z cache.
3. **Hosting:** lokalnie (`app.run`, 127.0.0.1:8050), bez deployu. `server = app.server`
   zostawiony pod ewentualny WSGI/gunicorn.

---

## Wdrożenie (Streamlit Community Cloud)

- App URL: https://btc-bottom-tracker-n5nan3lmjyvhyhcwprxqer.streamlit.app/ (publiczny).
  Main file: `app.py`, branch `main`, Python 3.14.
- `APP_MODE=demo` (seed, bez chmury) — build na 3.14 przeszedł, dashboard renderuje się
  w całości (gauge 1/6, 6 kart, panel DCA, wykresy, disclaimer). Potwierdzone na żywo.
- Auto-redeploy po każdym `git push` na `main`.
- Wariant Dash (app_dash.py) NIE jest deployowany — Streamlit Cloud go nie uruchamia
  (inny runtime); pozostaje lokalny.
- Przejście na LIVE bez redeployu: Manage app -> Settings -> Secrets -> wklej treść
  lokalnego secrets.toml (z kluczem JSON) i zmień APP_MODE na "live" (propaguje ~minutę).
  Wymaga wcześniej domknięcia sekcji "Do zrobienia ręcznie" (DDL + 3 zakładki w arkuszu).
- Klucz JSON NIGDY do repo (repo publiczne!) — tylko panel Secrets. .gitignore to egzekwuje,
  ale przy każdym pushu sprawdzaj listę plików (SETUP_GITHUB.md krok 5).

---

## Konfiguracja na żywo (do secrets.toml — KLUCZA JSON tu NIE MA)

| Klucz | Wartość |
|---|---|
| `GCP_PROJECT_ID` | `btc-bottom-tracker-498120` |
| `BQ_DATASET` | `btc_tracker` |
| `BQ_LOCATION` | `EU` |
| `GOOGLE_SHEET_ID` | `19GCtFyNBKBEj3-jWOLYfNBEd-7jVIXigkDJBGW0vHRY` |
| `CONFIG_TABLE` | `config_thresholds_ext` (native: `config_thresholds`) |
| `DCA_TABLE` | `dca_tranches_ext` (native: `dca_tranches`) |
| service account | `btc-tracker-sa@btc-bottom-tracker-498120.iam.gserviceaccount.com` |
| plik klucza | `btc-bottom-tracker-498120-56eabcdb1342.json` — trzymany lokalnie POZA repo, w `%USERPROFILE%\.secrets\` (NIE w Downloads, NIE w repo) |

Stan GCP: projekt + billing (alert $1); API (BigQuery/Sheets/Drive) on; dataset `btc_tracker`
w EU; SA z rolami (Editor/Viewer — do zwężenia do `BigQuery Job User` + `Data Editor`); arkusz
udostępniony SA jako writer.

---

## Dług techniczny (do sprzątnięcia — NIE blokuje 05)

- **FIX (krok 04): `text_pl.STATUS_PL` brakujące.** `components.dca_panel` wołał `T.STATUS_PL`,
  którego nie było w `text_pl.py` → `AttributeError` przy renderze DCA w Streamlicie. Dodano
  `STATUS_PL` do `text_pl.py`. Commit: `914d7f0`. Wariant Dash używał `dca.STATUS_PL` (odporny).
  Potwierdzony na żywo na deployu — panel DCA renderuje się poprawnie.
- **[ZROBIONE] Master prompt: „F&G < 25".** README.md, `ddl.sql` (commit `11f1e68`) oraz
  master prompt Projektu (instrukcje w ustawieniach Claude) — wszystkie spójne z configiem
  i `composite.py`. Dług zamknięty.
- **[C — DO POTWIERDZENIA] Zwężenie ról SA.** Notatki z wcześniejszych rozmów mówią, że
  zostało zrobione (cron działa na wąskich rolach) — potwierdzić w konsoli GCP (IAM) i
  wtedy zamknąć ten punkt. Opis pierwotny: Service account ma szerokie `Editor`/`Viewer` — zwęzić do
  **`BigQuery Job User`** + **`BigQuery Data Editor`** (i Sheets/Drive tylko tam, gdzie wymagane).
  Priorytet podniesiony w kroku 12: ten sam klucz SA leży teraz w **dwóch** miejscach (Streamlit
  Cloud + GitHub Secrets), więc minimalizacja uprawnień ogranicza skutki ewentualnego wycieku.

## Do zrobienia ręcznie zanim ruszy LIVE (HISTORYCZNE — live działa od czerwca 2026)

Zostawione jako instrukcja odtworzenia środowiska od zera.

1. DDL: tabela native `indicator_readings` tworzy się **sama** (run_ingest/backfill —
   `ensure_readings_table`). Ręcznie z `src/warehouse/ddl.sql` trzeba odpalić już tylko
   tabele EXTERNAL (`config_thresholds_ext`, `dca_tranches_ext`) podpięte pod arkusz.
2. W arkuszu: 3 zakładki `indicator_readings`, `config_thresholds`, `dca_tranches`. Wkleić
   `data/sheets_tab_config_thresholds.csv` (A:G) i `sheets_tab_dca_tranches.csv` (A:I).
   Nagłówki `indicator_readings` wg `docs/SHEETS_LAYOUT.md`.
   **Skrót:** `scripts/bootstrap_sheet.py` automatyzuje ten krok — tworzy i wypełnia
   3 zakładki (`config_thresholds`, `dca_tranches`, `indicator_readings`) w arkuszu.
   Jest idempotentny (pomija zakładki, które już mają dane; `BTT_BOOTSTRAP_FORCE=1`
   czyści i nadpisuje). Uruchamiany lokalnie kluczem SA (`GOOGLE_APPLICATION_CREDENTIALS`
   / `GCP_SERVICE_ACCOUNT_JSON`): `python scripts\bootstrap_sheet.py`.
3. Uzupełnić wartości ręczne (`mvrv_z_score`, `nupl`, `whale_accumulating`, `ath_date`).
4. Sekrety: skopiować `.streamlit/secrets.toml.example` → `secrets.toml`, wkleić pola klucza JSON,
   `APP_MODE="live"`.

---

## Pułapki napotkane (żeby nie powtarzać)

- **Org secure-by-default** włączała `iam.disableServiceAccountKeyCreation` — rozwiązane rolą
  `orgpolicy.policyAdmin` na poziomie organizacji `poplawski-sebastian94-org`.
- External nad Sheets bez scope `auth/drive` => 403.
- **Binance geoblokuje US (HTTP 451):** z amerykanskich IP (m.in. Streamlit Cloud) `klines`
  padaja, wiec `ma_200w=None`. Fix (07): w `price_binance.py` swiece tygodniowe maja fallback na
  Kraken (`/0/public/OHLC`, `interval=10080`) — na chmurze/US ida z Krakena. Binance zostaje
  pierwszym zrodlem lokalnie (EU).
- **Cena spot z US — trojstopniowy fallback (09):** sam Binance->CoinGecko nie wystarczal
  (Binance 451 z US, a CoinGecko bywa rate-limitowany 429 z IP Streamlit Cloud) -> `price_usd=None`,
  przez co karta „Cena / 200W MA" gasla i DCA traci cene biezaca. Fix: `fetch_spot_price` ma teraz
  lancuch **Binance -> CoinGecko -> Kraken** (`/0/public/Ticker`, `pair=XBTUSD`, cena = `c[0]`).
  Kraken nie geoblokuje US i jest juz uzywany do swiec tygodniowych (07).
- **Konflikt zależności:** `pandas==3.0.3` × `streamlit<3` → ResolutionImpossible. Fix: odpiąć pandas.
- **PowerShell ≠ cmd:** `set VAR=1` nie działa; używać `$env:VAR = "1"`. venv: `.venv\Scripts\activate`.
- **02-API live (2026-06-08):** dry-run zwrócił price_usd≈63941, ma_200w≈61827, **fear_greed=8**
  (głęboki Extreme Fear; snapshot z 1.06 miał ~23 — sentyment mocno spadł). F&G<25 dalej aktywny.
- **03 — schemat indicatorów:** w configu klucz to `mvrv_z_score`/`nupl`/`fear_greed`/
  `days_since_ath`/`whale_accumulating` (1:1 z kolumnami readings) ORAZ `price_to_200w_ratio`
  (computed, NIE kolumna). `composite.derive_values` to obsługuje — przy dodaniu wskaźnika
  pamiętać o tej różnicy.
- **03 — bool vs liczba:** `whale_accumulating` jest bool; operatory liczbowe celowo go
  odrzucają (`_to_number` zwraca None dla bool), więc działa tylko `is_true`.
- **08 — `days_since_ath` computed:** liczony automatycznie z `ath_date`
  (= `reading_date` − `ath_date`; gdy brak `reading_date` → dziś) w `composite.derive_values`.
  Wpisujesz ATH RAZ, nie aktualizujesz licznika co tydzień. Computed wygrywa z wpisem ręcznym;
  ręczny `days_since_ath` to fallback gdy `ath_date` puste (seed z oboma null działa bez zmian).
- **Cron wyłączony po 60 dniach bez aktywności (2026-11-08 → 2026-12-05):** GitHub sam
  wyłącza zaplanowane workflowy w publicznym repo, gdy przez 60 dni nie było aktywności
  (ostatni commit: 2026-09-09). Objaw: wykresy urywają się, a nagłówek dashboardu tego NIE
  sygnalizuje (pokazuje tylko wiek wpisu ręcznego). Naprawa: Actions → `ingest-daily` →
  **Enable workflow** → Run workflow, potem `backfill-gap` (krok 22) na dziurę.
  - **Zapobieganie — ROZSTRZYGNIĘTE (2026-12-06):** automatyczny „keepalive” (workflow
    sam się ponownie włącza przez API) działa technicznie, ale GitHub zablokował
    najpopularniejszą akcję tego typu (`gautamkrishnar/keepalive-workflow`) za naruszenie
    regulaminu — świadomie NIE wdrożono. Zamiast tego krok 23: baner w dashboardzie, gdy
    automat nie pisze od ponad 2 dni. Cron dalej wyłączy się po 60 dniach bez commitów —
    baner sprawia, że widać to od razu, a naprawa to dwa kliknięcia. Trwałe rozwiązanie
    (gdyby było potrzebne): harmonogram poza GitHubem, np. Cloud Scheduler.
- **Cron 06:00 UTC startuje realnie ~12–14 UTC:** GitHub opóźnia zaplanowane workflowy
  przy dużym obciążeniu. Dzisiejszy wiersz pojawia się więc po południu czasu PL — to
  normalne, baner (krok 23) reaguje dopiero po 2 dniach.
- **Wpis ręczny bez `add_reading.py` (2026-12-06):** wiersz z 2026-12-06 w arkuszu został
  dopisany przez konektor Google Sheets (z telefonu), jako tekst z kropką dziesiętną — jak
  robi to skrypt. Źródła bez logowania: MVRV-Z i NUPL z `charts.bitbo.io` (MVRV-Z z
  CryptoQuant ma INNY wzór — nie mieszać).

## Czego pilnować

- Klucz JSON: NIGDY do repo/na czat/na publiczne foldery. Tylko lokalnie + panel Streamlit Cloud.
- Repo PUBLICZNE — `.gitignore` i tak blokuje sekrety; sprawdzać listę przed pushem.
- Zapytania BQ: `SELECT` tylko potrzebnych kolumn + filtr po dacie (free tier 1 TB/mies.).
- **Fixture vs config:** `seed_snapshot_2026-06-01.json` ma `expected_composite_count=1` Z REGUŁY
  (F&G<25). Przy zmianie progu/odczytu zaktualizować seed — demo, `test_signals.py` i
  `composite.py` nie mogą się rozjeżdżać.
- W UI zawsze disclaimer: „narzędzie analityczne, nie porada inwestycyjna" (stała
  `composite.DISCLAIMER` + pole `CompositeResult.disclaimer`).
- **Metodologia:** framework = strukturalny obiektyw, NIE zwalidowany predyktor (~3–4 dna, 6
  parametrów → fit gwarantowany; MVRV Z i NUPL redundantne). Werdykt opisowy, bez „kup/sprzedaj".

## Pomocne: co Claude może zrobić sam w Projekcie

- **Repo GitHub (od 2026-12-06):** Claude ma dostęp do repo — czyta kod, commituje na
  gałęzie `claude/…`, otwiera PR-y i uruchamia workflowy (`workflow_dispatch`). Merge
  robi właściciel (albo Claude na wyraźną prośbę). Lokalny Claude Code nie jest potrzebny.
- **Google Sheets / Drive:** odczyt i dopisywanie wierszy w arkuszu (wpis z telefonu).
- Czego NIE: konsola GCP (IAM/API/dataset/klucze), bezpośredni dostęp do BigQuery (klucz SA
  jest tylko w GitHub Actions i Streamlit Cloud).
