"""Party Wire command-line entry point."""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path
from typing import Any

from partywire.audio import AudioPublisher, SoxConverter
from partywire.config import ConfigurationError, PartyWireConfig, load_config
from partywire.content import ContentLibrary
from partywire.logging import configure_logging, service_logger
from partywire.service import ServiceUnavailableError
from partywire.services.jokes import JokesService, format_joke
from partywire.services.weather import JsonCache, WeatherService
from partywire.tts import create_tts_provider


SERVICE_REGISTRY: dict[str, type[Any]] = {
    "weather": WeatherService,
    "jokes": JokesService,
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="partywire",
        description="Generate telephone announcements for Party Wire services.",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="configuration file (default: $PARTYWIRE_CONFIG or /opt/partywire/config/services.yaml)",
    )
    parser.add_argument("--verbose", action="store_true", help="enable debug logging")
    subparsers = parser.add_subparsers(dest="command", required=True)

    weather_parser = subparsers.add_parser("weather", help="generate the weather announcement")
    weather_parser.add_argument("--force", action="store_true", help="bypass a fresh API cache")
    weather_parser.add_argument(
        "--text-only", action="store_true", help="print text without generating audio"
    )

    jokes_parser = subparsers.add_parser("jokes", help="manage the Dial-a-Joke library")
    joke_mode = jokes_parser.add_mutually_exclusive_group()
    joke_mode.add_argument(
        "--refresh", action="store_true", help="import jokes and generate missing audio"
    )
    joke_mode.add_argument(
        "--text-only", action="store_true", help="preview a local joke without recording a play"
    )
    jokes_parser.add_argument(
        "action", nargs="?", choices=("list", "disable", "enable"), help="library action"
    )
    jokes_parser.add_argument("item_id", nargs="?", type=int, help="joke ID for enable/disable")

    subparsers.add_parser("list", help="list available services")
    subparsers.add_parser("status", help="show generated audio and cache status")
    return parser


def _age_text(timestamp: float) -> str:
    age = max(0, int(time.time() - timestamp))
    if age < 60:
        return f"{age} seconds ago"
    minutes = age // 60
    if minutes < 60:
        return f"{minutes} minute{'s' if minutes != 1 else ''} ago"
    hours = minutes // 60
    return f"{hours} hour{'s' if hours != 1 else ''} ago"


def print_status(config: PartyWireConfig) -> int:
    print("Party Wire")
    overall_ok = True
    for name, service_class in SERVICE_REGISTRY.items():
        settings = config.services.get(name, {})
        state = "enabled" if settings.get("enabled", False) else "disabled"
        if name == "jokes":
            library = ContentLibrary(config.system.temp_dir / "jokes" / "library.sqlite3")
            stats = library.stats("jokes")
            audio_dir = config.system.audio_dir / "jokes"
            audio_files = (
                sum(
                    1
                    for path in audio_dir.glob("*.ulaw")
                    if path.is_file() and path.stat().st_size > 0
                )
                if audio_dir.is_dir()
                else 0
            )
            print("Dial-a-Joke:")
            print(f"  {state}")
            print(f"  {stats.enabled} enabled joke{'s' if stats.enabled != 1 else ''}")
            print(f"  {audio_files} audio file{'s' if audio_files != 1 else ''}")
            if stats.last_refresh_at is not None:
                print(f"  last refresh {_age_text(stats.last_refresh_at)}")
            else:
                print("  never refreshed")
            if settings.get("enabled", False) and (stats.enabled == 0 or audio_files == 0):
                overall_ok = False
            continue
        output_path = config.system.audio_dir / service_class.output_filename
        if output_path.is_file() and output_path.stat().st_size > 0:
            print(f"{name.title()}: {state}, last generated {_age_text(output_path.stat().st_mtime)}")
            print(f"Generated audio: OK ({output_path})")
        else:
            print(f"{name.title()}: {state}, no generated announcement")
            print(f"Generated audio: missing ({output_path})")
            if settings.get("enabled", False):
                overall_ok = False

        if name == "weather":
            cache = JsonCache(config.system.temp_dir / "weather.json").read()
            max_age = int(settings.get("cache_seconds", 300))
            cache_state = "fresh" if JsonCache(
                config.system.temp_dir / "weather.json"
            ).is_fresh(cache, max_age) else ("stale" if cache else "missing")
            print(f"Cache: {cache_state}")
    return 0 if overall_ok else 1


def list_services(config: PartyWireConfig) -> int:
    for name in SERVICE_REGISTRY:
        enabled = bool(config.services.get(name, {}).get("enabled", False))
        print(f"{name}\t{'enabled' if enabled else 'disabled'}")
    return 0


def run_jokes(config: PartyWireConfig, args: argparse.Namespace, logger: object) -> int:
    log = service_logger(logger, "jokes")
    needs_audio = not args.text_only and args.action not in {"list", "enable", "disable"}
    publisher = None
    if needs_audio:
        publisher = AudioPublisher(create_tts_provider(config.tts), SoxConverter(), log)
    service = JokesService(config, publisher, log)

    if args.action is not None and (args.refresh or args.text_only):
        raise ConfigurationError("Joke library actions cannot be combined with command flags")

    if args.action == "list":
        if args.item_id is not None:
            raise ConfigurationError("partywire jokes list does not accept a joke ID")
        service.library.initialize()
        for item in service.library.list_items("jokes"):
            state = "enabled" if item.enabled else "disabled"
            preview = item.full_text if len(item.full_text) <= 90 else item.full_text[:87] + "..."
            print(f"{item.id:06d}\t{state}\tplays={item.play_count}\t{preview}")
        return 0
    if args.action in {"enable", "disable"}:
        if args.item_id is None:
            raise ConfigurationError(f"partywire jokes {args.action} requires a joke ID")
        if args.item_id < 1:
            raise ConfigurationError("Joke IDs must be positive integers")
        service.library.initialize()
        enabled = args.action == "enable"
        if not service.library.set_enabled("jokes", args.item_id, enabled):
            raise ServiceUnavailableError(f"Joke {args.item_id:06d} was not found")
        print(f"Joke {args.item_id:06d} {'enabled' if enabled else 'disabled'}")
        return 0
    if args.item_id is not None:
        raise ConfigurationError("A joke ID may only be used with enable or disable")
    if args.text_only:
        print(format_joke(service.preview()))
        return 0

    result = service.refresh() if args.refresh else service.maintain()
    if args.refresh:
        print(
            f"Fetched {result.fetched}; accepted {result.accepted}; "
            f"rejected {result.rejected}; duplicates {result.duplicates}; "
            f"disabled by audit {result.disabled_by_audit}; "
            f"generated {result.generated}; generation failures {result.generation_failures}."
        )
    return 0 if result.success else 1


def run_service(config: PartyWireConfig, args: argparse.Namespace, logger: object) -> int:
    if args.command == "jokes":
        return run_jokes(config, args, logger)
    service_class = SERVICE_REGISTRY[args.command]
    log = service_logger(logger, args.command)
    publisher = None
    if not args.text_only:
        provider = create_tts_provider(config.tts)
        publisher = AudioPublisher(provider, SoxConverter(), log)
    service = service_class(config, publisher, log)
    result = service.run(force=args.force, text_only=args.text_only)
    if args.text_only and result.text:
        print(result.text)
    return 0 if result.success else 1


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config)
    except ConfigurationError as exc:
        print(f"partywire: configuration error: {exc}", file=sys.stderr)
        return 2

    if args.command == "list":
        return list_services(config)
    if args.command == "status":
        return print_status(config)

    try:
        logger = configure_logging(config.system.log_dir, verbose=args.verbose)
    except OSError as exc:
        print(f"partywire: could not initialize logging: {exc}", file=sys.stderr)
        return 2

    try:
        return run_service(config, args, logger)
    except (ConfigurationError, ServiceUnavailableError) as exc:
        logger.error("%s", exc, extra={"service": getattr(args, "command", "core")})
        print(f"partywire: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        logger.exception(
            "Unexpected failure: %s", exc, extra={"service": getattr(args, "command", "core")}
        )
        print(f"partywire: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
