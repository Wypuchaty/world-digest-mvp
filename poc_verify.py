"""
Faza 0 / Proof of Concept dla World Digest MVP.
Weryfikuje:
1) Dostępność 8 kanałów RSS, wpisy z ostatnich 24h oraz status FULL_TEXT vs SNIPPET_ONLY.
2) Opcjonalnie (gdy ustawiono GEMINI_API_KEY): 1 testowe przejście lejka LLM
   ze Structured Outputs (JSON Schema) i deterministyczną blokadą left_perspective: null.

Uruchomienie:
  python poc_verify.py --rss-only
  python poc_verify.py
"""

from __future__ import annotations

import argparse
import calendar
import json
import os
import re
from datetime import datetime, timedelta, timezone
from html import unescape
from pathlib import Path
from typing import Literal, Optional

import feedparser
import httpx
from dotenv import load_dotenv
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parent
SOURCES_PATH = ROOT / "config" / "sources.json"
OUT_DIR = ROOT / "output"

FULL_TEXT_CHAR_THRESHOLD = 900
HEADERS = {
    "User-Agent": "WorldDigestMVP/0.1 (+local personal RSS reader)"
}


def strip_html(raw: str) -> str:
    if not raw:
        return ""
    text = re.sub(r"<[^>]+>", " ", raw)
    text = unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def extract_entry_text(entry) -> str:
    parts: list[str] = []
    if entry.get("content"):
        for c in entry.content:
            val = c.get("value", "") if isinstance(c, dict) else ""
            if val:
                parts.append(val)
    if entry.get("summary"):
        parts.append(entry.summary)
    if entry.get("description"):
        parts.append(entry.description)
    # Wybierz najdłuższy dostępny wariant
    cleaned = [strip_html(p) for p in parts if p]
    return max(cleaned, key=len, default="")


def parse_entry_datetime(entry) -> Optional[datetime]:
    parsed = entry.get("published_parsed") or entry.get("updated_parsed")
    if not parsed:
        return None
    ts = calendar.timegm(parsed)
    return datetime.fromtimestamp(ts, tz=timezone.utc)


def check_sources(sources: list[dict], hours: int = 24) -> tuple[list[dict], list[dict]]:
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    report_rows: list[dict] = []
    articles: list[dict] = []

    with httpx.Client(headers=HEADERS, follow_redirects=True, timeout=15.0) as client:
        for src in sources:
            row = {
                "id": src["id"],
                "name": src["name"],
                "role": src["role"],
                "rss_url": src["rss_url"],
                "http_status": None,
                "total_entries": 0,
                "last_24h": 0,
                "avg_chars": 0,
                "coverage_status": "ERROR",
                "error": None,
            }
            try:
                resp = client.get(src["rss_url"])
                row["http_status"] = resp.status_code
                if resp.status_code != 200:
                    row["error"] = f"HTTP {resp.status_code}"
                    report_rows.append(row)
                    continue

                feed = feedparser.parse(resp.text)
                entries = feed.entries or []
                row["total_entries"] = len(entries)
                if not entries:
                    row["error"] = "Brak wpisów w kanale (pusty lub niepoprawny XML)"
                    report_rows.append(row)
                    continue

                char_lengths: list[int] = []
                recent_count = 0
                for e in entries:
                    body = extract_entry_text(e)
                    char_lengths.append(len(body))
                    dt = parse_entry_datetime(e)
                    is_recent = (dt is not None and dt >= cutoff)
                    if is_recent:
                        recent_count += 1
                    articles.append(
                        {
                            "source_id": src["id"],
                            "source_name": src["name"],
                            "role": src["role"],
                            "title": strip_html(e.get("title", "")),
                            "url": e.get("link", ""),
                            "published_utc": dt.isoformat() if dt else None,
                            "is_recent_24h": is_recent,
                            "text": body,
                            "char_len": len(body),
                            "coverage_status": (
                                "FULL_TEXT" if len(body) >= FULL_TEXT_CHAR_THRESHOLD else "SNIPPET_ONLY"
                            ),
                        }
                    )

                avg_len = int(sum(char_lengths) / len(char_lengths)) if char_lengths else 0
                row["last_24h"] = recent_count
                row["avg_chars"] = avg_len
                row["coverage_status"] = (
                    "FULL_TEXT" if avg_len >= FULL_TEXT_CHAR_THRESHOLD else "SNIPPET_ONLY"
                )
            except Exception as exc:
                row["error"] = str(exc)

            report_rows.append(row)

    return report_rows, articles


class CitedPoint(BaseModel):
    text: str
    source_url: str
    source_name: str


class TopicSynthesis(BaseModel):
    topic_headline_pl: str = Field(..., description="Neutralny tytuł bez clickbaitu po polsku")
    facts: list[CitedPoint]
    left_perspective: Optional[list[CitedPoint]] = None
    coverage_status: Literal["FULL_TEXT", "SNIPPET_ONLY"]


class DigestPoC(BaseModel):
    topics: list[TopicSynthesis]


def run_llm_poc(articles: list[dict]) -> dict:
    from google import genai
    from google.genai import types

    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key or api_key == "your_gemini_api_key_here":
        raise RuntimeError("Brak poprawnego GEMINI_API_KEY w środowisku / pliku .env.")

    stage2_model = os.getenv("GEMINI_STAGE2_MODEL", "gemini-2.5-flash")
    client = genai.Client(api_key=api_key)

    # Test deterministyczny: wybierz maksymalnie 2 artykuły WYŁĄCZNIE z roli FAKT
    # aby sprawdzić, czy model zwróci left_perspective: null.
    fact_only_sample = [a for a in articles if a["role"] == "FAKT" and a["url"]][:2]
    if not fact_only_sample:
        raise RuntimeError("Brak dostępnych artykułów FAKT do testu LLM.")

    allowed_urls = {a["url"] for a in fact_only_sample}
    has_perspective = any(a["role"] == "PERSPEKTYWA" for a in fact_only_sample)

    prompt = (
        "Jesteś syntezatorem wiadomości po polsku.\n"
        "Zasady krytyczne:\n"
        "- Pisz wyłącznie po polsku, neutralnie, bez clickbaitu, bez wykrzykników i metafor.\n"
        "- Jeśli w danych wejściowych NIE MA żadnego artykułu z rolą PERSPEKTYWA, "
        "pole left_perspective MUSI mieć wartość null. Nie wolno dopisywać komentarza z pamięci.\n"
        "- Każdy source_url musi dokładnie pochodzić z listy wejściowej.\n"
        "- Jeśli coverage_status artykułu to SNIPPET_ONLY, nie zgaduj brakujących faktów.\n\n"
        f"DANE WEJŚCIOWE (JSON):\n{json.dumps(fact_only_sample, ensure_ascii=False, indent=2)}"
    )

    resp = client.models.generate_content(
        model=stage2_model,
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=DigestPoC,
            temperature=0.1,
        ),
    )

    parsed = DigestPoC.model_validate_json(resp.text)
    data = parsed.model_dump()

    # Walidacja deterministyczna (twarda blokada anty-halucynacyjna)
    validation_errors: list[str] = []
    for t in data["topics"]:
        for pt in t["facts"]:
            if pt["source_url"] not in allowed_urls:
                validation_errors.append(f"Nieznany source_url w facts: {pt['source_url']}")
        if not has_perspective and t["left_perspective"] is not None:
            validation_errors.append(
                "Model nie ustawił left_perspective: null mimo braku źródeł PERSPEKTYWA — "
                "walidator nadpisuje na null."
            )
            t["left_perspective"] = None

    return {
        "model": stage2_model,
        "has_perspective_in_input": has_perspective,
        "allowed_urls": sorted(allowed_urls),
        "validation_errors": validation_errors,
        "result": data,
    }


def main() -> None:
    load_dotenv(ROOT / ".env")
    parser = argparse.ArgumentParser(description="Faza 0 PoC: weryfikacja RSS i lejka LLM.")
    parser.add_argument("--rss-only", action="store_true", help="Uruchom wyłącznie test kanałów RSS.")
    args = parser.parse_args()

    sources = json.loads(SOURCES_PATH.read_text(encoding="utf-8"))
    rows, articles = check_sources(sources)

    print("\n=== RAPORT KANAŁÓW RSS (Faza 0) ===")
    print(f"{'ŹRÓDŁO':34} | {'ROLA':11} | {'HTTP':4} | {'WPISY':5} | {'24H':3} | {'ŚR.ZNAK':7} | {'STATUS':12}")
    print("-" * 96)
    for r in rows:
        http_s = str(r["http_status"]) if r["http_status"] is not None else "-"
        print(
            f"{r['name'][:34]:34} | {r['role']:11} | {http_s:4} | "
            f"{r['total_entries']:5} | {r['last_24h']:3} | {r['avg_chars']:7} | {r['coverage_status']:12}"
        )
        if r["error"]:
            print(f"   -> błąd: {r['error']}")

    OUT_DIR.mkdir(exist_ok=True)
    rss_out = OUT_DIR / "poc_rss_report.json"
    rss_out.write_text(
        json.dumps({"rows": rows, "sample_count": len(articles)}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"\nZapisano raport RSS: {rss_out}")

    if args.rss_only:
        return

    print("\n=== TEST LEJKA LLM (Structured Outputs + null check) ===")
    llm_result = run_llm_poc(articles)
    llm_out = OUT_DIR / "poc_llm_test.json"
    llm_out.write_text(json.dumps(llm_result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Zapisano wynik testu LLM: {llm_out}")
    if llm_result["validation_errors"]:
        print("Uwagi walidatora:")
        for err in llm_result["validation_errors"]:
            print(f" - {err}")
    else:
        print("Walidacja OK: wszystkie source_url na liście i left_perspective == null.")


if __name__ == "__main__":
    main()
