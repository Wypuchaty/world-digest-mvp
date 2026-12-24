# World Digest MVP — Plan rozwoju (Faza 4 i Backlog)

## 1. Status dotychczasowego planu (z `BRIEF.md`)

Dotychczasowe fazy zostały w pełni zrealizowane i zatwierdzone w commicie `c7879e4`:
- **Faza 0 (PoC):** `[x]` weryfikacja 8 kanałów RSS i testowe przejście lejka LLM z walidacją JSON Schema.
- **Faza 1 (`src/fetcher.py`, `src/validator.py`):** `[x]` pobieranie RSS, full-text enrichment, walidacja deterministyczna URL i `left_perspective: null`.
- **Faza 2 (`src/llm_pipeline.py`):** `[x]` dwuetapowy lejek Gemini (selekcja + synteza z JSON Schema).
- **Faza 3 (`src/renderer.py`, `templates/digest.html`, `run.py`):** `[x]` statyczny renderer HTML w standardzie AuDHD (4 motywy, estymator czasu czytania całego wydania, rytuał domknięcia).

## 2. Narzędzia (skille i wtyczki)

- **Użyję:**
  - `audhd-ui-standard` — weryfikacja sensorycznego bezpieczeństwa zmian UI (paleta, kontrast, brak czerwieni i bodźców alarmowych).
  - `modern-web-guidance` — sprawdzenie nowoczesnych wzorców HTML/CSS/DOM przed edycją `templates/digest.html`.
  - `pre-commit-audit` — kontrola diffu, uruchomienie testów `pytest` i brak wycieków sekretów po każdym etapie.
- **Warto doinstalować (opcjonalnie):** brak wymaganych wtyczek do Fazy 4 (wszystko działa lokalnie w Pythonie i statycznym HTML).

## 3. Faza 4 — Rekomendowana Trójka (tryb: 1 etap = 1 konwersacja)

### [x] Etap 4.1 — Pokrycie źródeł (`FAKT` / `PERSPEKTYWA`) + „Martwe pole” (Blindspot)
- **Pliki:** `src/renderer.py`, `templates/digest.html`, `tests/test_renderer.py`.
- **Zakres:**
  - Zliczanie unikalnych źródeł z koszyków `FAKT` oraz `PERSPEKTYWA` per wątek.
  - Dyskretny pasek/etykieta proporcji (bez czerwieni, w palecie `slate` / `amber`).
  - Neutralna adnotacja „Martwe pole”, gdy wątek występuje tylko po jednej stronie (np. brak głosu z koszyka `PERSPEKTYWA` lub brak `FAKT`).
- **Weryfikacja:**
  - Testy jednostkowe `pytest`.
  - Render offline: `python run.py --from-json output/digest_2026-12-20.json --no-open`.

### [x] Etap 4.2 — Tryb „Szybki skan” + Odhaczanie przeczytanych + „Kopiuj jako Markdown”
- **Pliki:** `src/renderer.py`, `templates/digest.html`, `tests/test_renderer.py`.
- **Zakres:**
  - Przełącznik gęstości *Szybki skan / Pełne wydanie* w nagłówku (w trybie skanu widoczny nagłówek + lead + źródła).
  - Czas czytania per wątek (obok istniejącego estymatora dla całego wydania).
  - Przycisk *„Przeczytane”* przy każdym wątku (zapis w `localStorage`, delikatne przygaszenie karty, zero czerwonych liczników).
  - Przycisk *„Kopiuj jako Markdown”* (kopiuje nagłówek, fakty, perspektywę i linki źródłowe + spokojne potwierdzenie).
- **Weryfikacja:**
  - Testy jednostkowe `pytest`.
  - Render offline i kontrola działania w przeglądarce.

### [x] Etap 4.3 — Archiwum „Time Travel” (`← Poprzednie | Archiwum | Następne →` + `output/index.html`)
- **Pliki:** `src/renderer.py`, `templates/digest.html`, `run.py`, `tests/test_renderer.py`.
- **Zakres:**
  - Skanowanie wydań `output/digest_YYYY-MM-DD.html`.
  - Statyczny pasek nawigacji między wydaniami w nagłówku/stopce.
  - Generowanie lekkiego `output/index.html` (lista wydań z datą, liczbą wątków i czasem czytania w stylu AuDHD).
  - Automatyczne odświeżanie linków sąsiednich wydań przy nowym uruchomieniu.
- **Weryfikacja:**
  - Testy jednostkowe `pytest` (w tym dla wielu dat w katalogu tymczasowym).
  - Render offline i sprawdzenie linków w `output/index.html`.

### [x] Etap 4.4 — Aplikacja PWA + GitHub Pages + Automat poranny (`06:30` CET)
- **Pliki:** `templates/pwa/*`, `templates/digest.html`, `templates/index.html`, `src/renderer.py`, `.github/workflows/daily-digest.yml`, `tests/test_renderer.py`.
- **Zakres:**
  - Zasoby PWA (`manifest.webmanifest`, `sw.js`, `icon.svg`, `icon-192.png`, `icon-512.png`, `.nojekyll`) w palecie AuDHD (`#FAF7F2` / `#36526A`).
  - Rejestracja Service Workera (wyłącznie `http:`/`https:`), automatyczne kopiowanie zasobów przy generowaniu archiwum.
  - Publikacja na GitHub Pages (gałąź `gh-pages`) przez GitHub Actions (`cron: "30 5 * * *"` + `workflow_dispatch`).

## 4. Opcje dodatkowe (Backlog — do wyboru po zakończeniu Fazy 4)

- [x] **B1. Ciągłość wątków („Co się zmieniło od wczoraj”)** *(Techmeme / Kagi News)* — porównanie z wydaniami z ostatnich 3–5 dni, dyskretny znacznik „Kontynuacja” i 1 zdanie o nowościach.
- [x] **B2. Kluczowe cytaty i mikro-oś czasu w wątku** *(Kagi News)* — 1–2 dosłowne cytaty z przypisem + 2–3 punkty „Jak do tego doszło” wyłącznie na podstawie tekstów źródłowych.
- [x] **B3. Wyciszanie tematów / „Filtr przeciążenia” (Content Muting)** *(Kagi News / Inoreader)* — lokalna lista słów-kluczy zwijająca wybrane tematy za neutralną osłoną „Wyciszony temat — kliknij, aby pokazać”.
- [x] **B4. Nawigacja klawiaturą (`j`/`k`, `Enter`, `r`)** *(Miniflux / Brutalist Report)* — bezwizualne skróty klawiszowe do sprawnego przechodzenia po wątkach.
- [x] **B5. Wersja audio — „Poranny briefing do słuchania”** *(Readwise Reader / Particle)* — odsłuch lokalny (Web Speech API) lub generowany MP3 przez Gemini TTS.
- [x] **B6. Wzmocnienie ekstrakcji pełnej treści (`trafilatura`)** *(Inoreader)* — ewentualne rozszerzenie obecnego full-text enrichment dla źródeł wciąż wpadających w `SNIPPET_ONLY`.
- [x] **B7. Eksport do e-maila / newslettera (Gmail) lub lokalnego kanału RSS** *(1440 / Readwise)* — opcjonalna wysyłka porannego wydania na skrzynkę.
- [x] **B8. Sekcja „Więcej ze świata” (Opcja C: hybryda z Etapu 1)** — 5 głównych wątków z pełną syntezą Etapu 2 na górze wydania + do 30 dodatkowych klastrów prosto z Etapu 1 w domyślnie zwiniętej sekcji `<details>` (spójne z trybem Szybki skan, filtrem wyciszania, skrótami `j`/`k`/`Enter`/`r`, rytuałem domknięcia, odsłuchem audio i newsletterem HTML).
