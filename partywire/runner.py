"""Party Wire command-line entry point."""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path
from typing import Type

from partywire.audio import AudioPublisher, SoxConverter
from partywire.config import ConfigurationError, PartyWireConfig, load_config
from partywire.logging import configure_logging, service_logger
from partywire.service import Service, ServiceUnavailableError
from partywire.services.weather import JsonCache, WeatherService
from partywire.tts import create_tts_provider


SERVICE_REGISTRY: dict[str, Type[Service]] = {
    "weather": WeatherService,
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

    for service_name in SERVICE_REGISTRY:
        service_parser = subparsers.add_parser(
            service_name, help=f"generate the {service_name} announcement"
        )
        service_parser.add_argument(
            "--force", action="store_true", help="bypass a fresh API cache"
        )
        service_parser.add_argument(
            "--text-only", action="store_true", help="print text without generating audio"
        )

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


def run_service(config: PartyWireConfig, args: argparse.Namespace, logger: object) -> int:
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
