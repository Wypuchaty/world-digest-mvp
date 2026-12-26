# World Digest MVP — Lokalny agregator i syntezator wiedzy o świecie

## Cel
Lokalny agregator i syntezator wiadomości ze świata po polsku (MVP), zaprojektowany zgodnie ze specyfikacją ergonomii dla profilu AuDHD z raportu:
[System Projektowy HCI dla AuDHD](https://docs.google.com/document/d/1a6TJK_p8NtKjeFuMI4ZNIwuS8m9cH-KFzxKV037FaVA/edit?usp=drivesdk).

## Źródła (zamknięta lista MVP)
- **Rola `FAKT`:** BBC News (World), Deutsche Welle (DW), Ośrodek Studiów Wschodnich (OSW), Demagog.
- **Rola `PERSPEKTYWA` (wrażliwość lewicowa/progresywna):** Krytyka Polityczna, OKO.press, The Guardian (World), Jacobin.

## Reguły merytoryczne i anty-halucynacyjne
- Język wejścia: PL/EN. Język publikacji: zawsze PL.
- Okno czasowe: ostatnie 24 godziny, maks. 5–7 najważniejszych wątków.
- Filtr AI: zachowaj tematy społeczno-polityczne i regulacyjne (praca, prawo, geopolityka); odrzuć premiery modeli i newsy narzędziowe.
- `left_perspective` musi być `null`, jeśli w wątku brak źródła z koszyka `PERSPEKTYWA`.
- `coverage_status`: `FULL_TEXT` lub `SNIPPET_ONLY` (zakaz zgadywania z krótkich RSS).
- Walidacja deterministyczna: każdy `source_url` musi pochodzić z listy wejściowej.

## Wymagania HCI dla AuDHD (z raportu)
1. Sensorycznie bezpieczna paleta (ciepły pergamin/off-white + ciemnografit, bez `#FFFFFF`/`#000000` i jaskrawej żółci) + 4 motywy (jasny/ciemny × niski/wysoki kontrast) + `prefers-reduced-motion`.
2. Typografia zgodna z WCAG 2.2 SC 1.4.12: maks. 2 kroje bezszeryfowe + opcjonalny monospace, **zero kursywy**, interlinia ≥ 1.5×, odstęp akapitów ≥ 2×.
3. Progressive disclosure i limit opcji (5–7 wątków z rozwijaniem inline, bez modali i combo-boxów).
4. Dekryminalizacja czerwieni: statusy (np. `SNIPPET_ONLY`, błędy RSS) w *slate blue* / *muted amber* z pionowym paskiem po lewej, bez `!` i `ALL CAPS`.
5. Dosłowne mikrocopy (Fakt → Kontekst → Opcja) i wyraźny rytuał domknięcia (koniec przeglądu, bez infinite scrolla, pushy i serii).

## Architektura docelowa (Wariant A)
Statyczny HTML generowany lokalnym skryptem Pythona (`output/digest_YYYY-MM-DD.html`) i otwierany w domyślnej przeglądarce.
- LLM: Google Gemini API (`google-genai`), zmienna `GEMINI_API_KEY` w `.env`.
  - Etap 1 (selekcja): `gemini-3.5-flash-lite`
  - Etap 2 (synteza + JSON Schema): `gemini-3.8-flash` (konfigurowalne przez `.env`)

## Status faz
- **Faza 0 / Proof of Concept:** weryfikacja 8 kanałów RSS (`FULL_TEXT` vs `SNIPPET_ONLY`) + 1 testowe przejście lejka LLM z walidacją `JSON Schema` i blokadą `left_perspective: null`.
- **Faza 1:** `src/fetcher.py`, `src/validator.py` + testy.
- **Faza 2:** `src/llm_pipeline.py` (2 etapy LLM).
- **Faza 3:** `src/renderer.py`, `templates/digest.html`, `run.py` (HTML AuDHD).
