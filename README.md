# World Digest MVP

Codzienny agregator i syntezator wiadomości ze świata po polsku w standardzie ergonomii AuDHD (mobile-first, 4 motywy kontrastu, brak czerwieni i alarmizmu, rytuał domknięcia).

## Szybki start

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
Copy-Item .env.example .env
```

Uzupełnij w `.env`:
- `GEMINI_API_KEY` — klucz Google Gemini API (wymagany do pełnego uruchomienia).
- `GEMINI_STAGE1_MODEL` — opcjonalnie (domyślnie `gemini-3.5-flash-lite`).
- `GEMINI_STAGE2_MODEL` — opcjonalnie (domyślnie `gemini-3.8-flash`).
- `WORLD_DIGEST_SITE_URL` — opcjonalnie adres URL strony używany w `feed.xml` (domyślnie `https://wypuchaty.github.io/world-digest-mvp/`).

## Uruchamianie (CLI)

- Pełny przegląd (RSS → Gemini → JSON/HTML/RSS/PWA):
  ```powershell
  .\.venv\Scripts\python.exe run.py --no-open
  ```
- Tryb offline (render z zapisanego pliku JSON bez wywołań API):
  ```powershell
  .\.venv\Scripts\python.exe run.py --from-json output/digest_2026-12-20.json --no-open
  ```
- Dodatkowy eksport newslettera HTML (`output/newsletter_YYYY-MM-DD.html`):
  ```powershell
  .\.venv\Scripts\python.exe run.py --export-email --no-open
  ```

## Testy

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

## Automatyzacja i publikacja (GitHub Actions)

- `.github/workflows/daily-digest.yml` — uruchamia się codziennie o `05:30 UTC` (`06:30 CET` / `07:30 CEST`) oraz ręcznie (`workflow_dispatch`), generuje wydanie i publikuje na gałąź `gh-pages`. Wymaga sekretu repozytorium `GEMINI_API_KEY`.
- `.github/workflows/ci.yml` — automatycznie uruchamia `pytest` przy każdym `push` i `pull_request`.
