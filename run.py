from __future__ import annotations

import argparse
import sys
import webbrowser
from pathlib import Path
from typing import Optional

import httpx

from src.fetcher import SOURCES_PATH, fetch_all_feeds, load_sources
from src.llm_pipeline import (
    DEFAULT_MAX_SECONDARY_TOPICS,
    DEFAULT_MAX_TOPICS,
    DEFAULT_OUTPUT_DIR,
    run_pipeline,
    save_digest_json,
)
from src.renderer import (
    load_digest_artifact,
    render_from_json_file,
    save_digest_html,
    save_newsletter_html,
)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="World Digest MVP — lokalny agregator, syntezator i renderer HTML AuDHD."
    )
    parser.add_argument(
        "--from-json",
        type=str,
        default=None,
        help="Tryb offline: wyrenderuj HTML bezpośrednio z istniejącego pliku JSON DigestArtifact.",
    )
    parser.add_argument(
        "--hours",
        type=int,
        default=24,
        help="Okno czasowe w godzinach (domyślnie: 24).",
    )
    parser.add_argument(
        "--max-topics",
        type=int,
        default=DEFAULT_MAX_TOPICS,
        help=f"Maksymalna liczba głównych wątków w przeglądzie (domyślnie: {DEFAULT_MAX_TOPICS}).",
    )
    parser.add_argument(
        "--max-secondary-topics",
        type=int,
        default=DEFAULT_MAX_SECONDARY_TOPICS,
        help=(
            "Maksymalna liczba dodatkowych wątków w sekcji 'Więcej ze świata' "
            f"(domyślnie: {DEFAULT_MAX_SECONDARY_TOPICS})."
        ),
    )
    parser.add_argument(
        "--include-older",
        action="store_true",
        help="Uwzględnij artykuły starsze niż wskazane okno czasowe.",
    )
    parser.add_argument(
        "--sources",
        type=str,
        default=str(SOURCES_PATH),
        help="Ścieżka do pliku konfiguracji źródeł (domyślnie: config/sources.json).",
    )
    parser.add_argument(
        "--output-dir",
        type=str,
        default=str(DEFAULT_OUTPUT_DIR),
        help="Katalog wyjściowy dla plików JSON i HTML (domyślnie: output).",
    )
    parser.add_argument(
        "--stage1-model",
        type=str,
        default=None,
        help="Opcjonalne nadpisanie modelu selekcji (Etap 1).",
    )
    parser.add_argument(
        "--stage2-model",
        type=str,
        default=None,
        help="Opcjonalne nadpisanie modelu syntezy (Etap 2).",
    )
    parser.add_argument(
        "--export-email",
        action="store_true",
        help="Zapisz dodatkowo jednokolumnowy plik HTML newslettera (output/newsletter_YYYY-MM-DD.html).",
    )
    parser.add_argument(
        "--no-open",
        action="store_true",
        help="Nie otwieraj wygenerowanego pliku HTML w przeglądarce.",
    )
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    output_dir = Path(args.output_dir)

    try:
        if args.from_json:
            json_path = Path(args.from_json)
            artifact = load_digest_artifact(json_path)
            html_path = render_from_json_file(json_path, output_dir=output_dir)
            print(f"Wyrenderowano plik HTML z JSON: {html_path}")
            print(f"Zaktualizowano archiwum: {html_path.parent / 'index.html'}")
            print(f"Zaktualizowano kanał RSS: {html_path.parent / 'feed.xml'}")
            if args.export_email:
                newsletter_path = save_newsletter_html(artifact, output_dir=output_dir)
                print(f"Zapisano newsletter HTML: {newsletter_path}")
            if not args.no_open:
                webbrowser.open(html_path.resolve().as_uri())
            return 0

        sources = load_sources(Path(args.sources))
        statuses, articles = fetch_all_feeds(
            sources,
            hours=args.hours,
            only_recent=not args.include_older,
        )
        artifact = run_pipeline(
            articles,
            feed_statuses=statuses,
            stage1_model=args.stage1_model,
            stage2_model=args.stage2_model,
            max_topics=args.max_topics,
            max_secondary_topics=args.max_secondary_topics,
            window_hours=args.hours,
            output_dir=output_dir,
        )
        json_path = save_digest_json(artifact, output_dir=output_dir)
        html_path = save_digest_html(artifact, output_dir=output_dir)

        error_feeds = sum(1 for fs in statuses if fs.coverage_status == "ERROR")
        print(
            f"Zakończono przegląd. Kanały: {len(statuses)} (błędy: {error_feeds}), "
            f"artykuły: {len(articles)}, wątki główne: {len(artifact.digest.topics)}, "
            f"dodatkowe: {len(artifact.digest.secondary_topics)}."
        )
        print(f"Zapisano JSON: {json_path}")
        print(f"Zapisano HTML: {html_path}")
        print(f"Zaktualizowano archiwum: {html_path.parent / 'index.html'}")
        print(f"Zaktualizowano kanał RSS: {html_path.parent / 'feed.xml'}")
        if args.export_email:
            newsletter_path = save_newsletter_html(artifact, output_dir=output_dir)
            print(f"Zapisano newsletter HTML: {newsletter_path}")

        if not args.no_open:
            webbrowser.open(html_path.resolve().as_uri())
        return 0
    except (RuntimeError, FileNotFoundError, ValueError, TimeoutError, OSError, httpx.HTTPError) as exc:
        print(f"Błąd uruchomienia: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        exc_module = type(exc).__module__
        if exc_module.startswith("google.genai"):
            print(f"Błąd uruchomienia: {exc}", file=sys.stderr)
            return 1
        raise


if __name__ == "__main__":
    raise SystemExit(main())
