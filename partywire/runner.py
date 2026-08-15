"""Party Wire command-line entry point."""

from __future__ import annotations

import argparse
import logging
import sys
import time
from pathlib import Path
from typing import Any

from partywire.audio import AudioPublisher, SoxConverter
from partywire.catalog import TELEPHONE_SERVICES
from partywire.config import ConfigurationError, PartyWireConfig, load_config
from partywire.content import ContentLibrary
from partywire.logging import configure_logging, service_logger
from partywire.operator.config import load_operator_config
from partywire.service import ServiceUnavailableError
from partywire.services.jokes import JokesService, format_joke
from partywire.services.podcasts import (
    PodcastLibrary,
    PodcastsService,
    asterisk_paths,
    podcast_settings,
)
from partywire.services.stories import (
    StoriesService,
    asterisk_story_paths,
    format_bytes,
    valid_story_audio,
)
from partywire.services.weather import JsonCache, WeatherService
from partywire.tts import create_tts_provider


SERVICE_REGISTRY: dict[str, type[Any]] = {
    "weather": WeatherService,
    "jokes": JokesService,
    "stories": StoriesService,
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
        help=(
            "configuration file (default: $PARTYWIRE_CONFIG or "
            "/opt/partywire/config/services.yaml)"
        ),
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

    stories_parser = subparsers.add_parser("stories", help="manage Dial-a-Story")
    stories_parser.add_argument(
        "action",
        nargs="?",
        choices=("refresh", "list", "status", "enable", "disable", "info", "play-next", "init"),
        default="status",
    )
    stories_parser.add_argument("item_id", nargs="?", type=int, help="story ID")
    stories_parser.add_argument("--refresh", action="store_true", help="refresh the library")
    stories_parser.add_argument("--list", action="store_true", help="list the library")
    stories_parser.add_argument("--status", action="store_true", help="show library status")

    podcasts_parser = subparsers.add_parser("podcasts", help="manage the Kids Podcast Line")
    podcast_commands = podcasts_parser.add_subparsers(dest="podcast_action", required=True)
    podcast_commands.add_parser("list", help="list configured podcast shows")
    refresh_parser = podcast_commands.add_parser("refresh", help="refresh RSS and local audio")
    refresh_parser.add_argument("show_id", nargs="?", help="configured show ID")
    refresh_parser.add_argument(
        "--limit", type=int, default=None, help="maximum new episodes to process per show"
    )
    podcast_commands.add_parser("status", help="show local podcast cache status")
    episodes_parser = podcast_commands.add_parser("episodes", help="list known show episodes")
    episodes_parser.add_argument("show_id", help="configured show ID")
    info_parser = podcast_commands.add_parser("info", help="show episode metadata")
    info_parser.add_argument("show_id", help="configured show ID")
    info_parser.add_argument("episode_id", help="episode ID")
    for action in ("disable", "enable"):
        action_parser = podcast_commands.add_parser(action, help=f"{action} a local episode")
        action_parser.add_argument("show_id", help="configured show ID")
        action_parser.add_argument("episode_id", help="episode ID")
    next_parser = podcast_commands.add_parser("next", help="select from local cached episodes")
    next_parser.add_argument("show_id", nargs="?", help="configured show ID")
    podcast_commands.add_parser("prepare", help="generate local fallback and menu prompts")

    subparsers.add_parser("list", help="list available services")
    subparsers.add_parser("status", help="show generated audio and cache status")
    operator_parser = subparsers.add_parser("operator", help="manage telephone operator assets")
    operator_parser.add_argument(
        "action", choices=("prepare", "status"), nargs="?", default="status"
    )
    return parser


def _age_text(timestamp: float) -> str:
    age = max(0, int(time.time() - timestamp))
    if age < 60:
        return f"{age} seconds ago"
    minutes = age // 60
    if minutes < 60:
        return f"{minutes} minute{'s' if minutes != 1 else ''} ago"
    hours = minutes // 60
    if hours < 48:
        return f"{hours} hour{'s' if hours != 1 else ''} ago"
    days = hours // 24
    return f"{days} day{'s' if days != 1 else ''} ago"


def print_podcast_status(config: PartyWireConfig) -> bool:
    settings = config.services.get("podcasts", {})
    state = "enabled" if settings.get("enabled", False) else "disabled"
    print("Kids Podcast Line:")
    print(f"  {state}")
    try:
        _, shows = podcast_settings(config)
    except ConfigurationError as exc:
        print(f"  invalid configuration: {exc}")
        return False
    print(f"  multi-show mode: {settings.get('multi_show_mode', 'menu')}")
    podcast_library = PodcastLibrary(config.system.temp_dir / "podcasts" / "library.sqlite3")
    ok = True
    for show in shows.values():
        stats = podcast_library.stats(show.id)
        print(f"  {show.name}:")
        print(f"    {'enabled' if show.enabled else 'disabled'}")
        print(f"    {stats.cached} cached episode{'s' if stats.cached != 1 else ''}")
        print(
            f"    newest: {_age_text(stats.newest_published_at)}"
            if stats.newest_published_at is not None else "    newest: unavailable"
        )
        print(
            f"    last refresh: {_age_text(stats.last_refresh_at)}"
            if stats.last_refresh_at is not None else "    last refresh: never"
        )
        print(
            f"    last played: {_age_text(stats.last_played_at)}"
            if stats.last_played_at is not None else "    last played: never"
        )
        playable = 0
        root = config.system.audio_dir / "podcasts" / show.id
        for episode in podcast_library.list(show.id, cached_only=True):
            if episode.asterisk_filename and episode.intro_filename:
                audio = root / episode.asterisk_filename
                intro = root / episode.intro_filename
                if (
                    audio.is_file()
                    and audio.stat().st_size > 0
                    and intro.is_file()
                    and intro.stat().st_size > 0
                ):
                    playable += 1
        print(f"    audio: {'OK' if playable == stats.cached and playable > 0 else 'missing'}")
        if settings.get("enabled", False) and show.enabled and playable == 0:
            ok = False
    return ok


def print_status(config: PartyWireConfig) -> int:
    print("Party Wire")
    overall_ok = True
    for name, service_class in SERVICE_REGISTRY.items():
        settings = config.services.get(name, {})
        state = "enabled" if settings.get("enabled", False) else "disabled"
        if name not in config.services:
            print(f"{name.replace('_', ' ').title()}: disabled, not configured")
            continue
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
            if stats.last_played_at is not None:
                print(f"  last played {_age_text(stats.last_played_at)}")
            if settings.get("enabled", False) and (stats.enabled == 0 or audio_files == 0):
                overall_ok = False
            continue
        if name == "stories":
            library = ContentLibrary(config.system.temp_dir / "stories" / "library.sqlite3")
            stats = library.stats("stories")
            service = StoriesService(
                config, None, service_logger(logging.getLogger("partywire.status"), "stories")
            )
            storage = service.storage_stats()
            print("Dial-a-Story:")
            print(f"  {state}")
            playable = service.playable_count()
            print(
                f"  {stats.total} stories ({playable} playable, "
                f"{stats.total - stats.enabled} disabled)"
            )
            print(
                f"  storage {format_bytes(storage.library_bytes)} / "
                f"{format_bytes(storage.limit_bytes)}; "
                f"disk free {format_bytes(storage.disk_free_bytes)}"
            )
            if stats.last_refresh_at is not None:
                print(f"  last refresh {_age_text(stats.last_refresh_at)}")
            else:
                print("  never refreshed")
            if stats.last_played_at is not None:
                print(f"  last played {_age_text(stats.last_played_at)}")
            if settings.get("enabled", False) and playable == 0:
                overall_ok = False
            continue
        output_path = config.system.audio_dir / service_class.output_filename
        if output_path.is_file() and output_path.stat().st_size > 0:
            print(
                f"{name.title()}: {state}, last generated "
                f"{_age_text(output_path.stat().st_mtime)}"
            )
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
    if "podcasts" in config.services:
        overall_ok = print_podcast_status(config) and overall_ok
    return 0 if overall_ok else 1


def list_services(config: PartyWireConfig) -> int:
    for service in TELEPHONE_SERVICES:
        enabled = bool(config.services.get(service.key, {}).get("enabled", False))
        print(f"{service.key}\t{'enabled' if enabled else 'disabled'}")
    return 0


def run_podcasts(config: PartyWireConfig, args: argparse.Namespace, logger: object) -> int:
    log = service_logger(logger, "podcasts")
    needs_publisher = args.podcast_action in {"refresh", "prepare"}
    publisher = None
    if needs_publisher:
        publisher = AudioPublisher(create_tts_provider(config.tts), SoxConverter(), log)
    service = PodcastsService(config, publisher, log)
    action = args.podcast_action
    if action == "list":
        for show in service.shows.values():
            stats = service.library.stats(show.id)
            print(
                f"{show.id}\t{'enabled' if show.enabled else 'disabled'}\t"
                f"{stats.cached} cached\t{show.name}"
            )
        return 0
    if action == "refresh":
        result = service.refresh(args.show_id, limit=args.limit)
        print(
            f"Shows {result.shows}; feed items {result.feed_items}; eligible {result.eligible}; "
            f"downloaded {result.downloaded}; unchanged {result.unchanged}; "
            f"failed {result.failed}; evicted {result.evicted}."
        )
        return 0 if result.success else 1
    if action == "status":
        return 0 if print_podcast_status(config) else 1
    if action == "prepare":
        service.library.initialize()
        service.ensure_unavailable_audio()
        menu_path = service.ensure_menu_audio()
        print(f"Podcast fallback prompt: {service.unavailable_path}")
        if menu_path is not None:
            print(f"Podcast menu prompt: {menu_path}")
        return 0
    show = service.require_show(args.show_id)
    if action == "episodes":
        for episode in service.library.list(show.id):
            state = "enabled" if episode.enabled else "disabled"
            cache = "cached" if episode.asterisk_filename and episode.intro_filename else "pending"
            published = (
                time.strftime("%Y-%m-%d", time.localtime(episode.published_at))
                if episode.published_at is not None else "unknown-date"
            )
            print(
                f"{episode.id}\t{state}\t{cache}\t{published}\t"
                f"plays={episode.play_count}\t{episode.title}"
            )
        return 0
    if action == "info":
        episode = service.library.get(show.id, args.episode_id)
        if episode is None:
            raise ServiceUnavailableError(f"Podcast episode {args.episode_id} was not found")
        print(f"Show: {show.name}")
        print(f"ID: {episode.id}")
        print(f"Title: {episode.title}")
        print(f"GUID: {episode.source_guid or 'unavailable'}")
        print(f"Published: {episode.published_at or 'unavailable'}")
        print(f"Duration: {episode.duration_seconds or 'unavailable'}")
        print(f"Media: {episode.media_url}")
        print(f"Enabled: {'yes' if episode.enabled else 'no'}")
        print(f"Cached: {'yes' if episode.asterisk_filename else 'no'}")
        print(f"Play count: {episode.play_count}")
        return 0
    if action in {"enable", "disable"}:
        service.library.initialize()
        enabled = action == "enable"
        if not service.library.set_enabled(show.id, args.episode_id, enabled):
            raise ServiceUnavailableError(f"Podcast episode {args.episode_id} was not found")
        print(f"Episode {args.episode_id} {'enabled' if enabled else 'disabled'}")
        return 0
    if action == "next":
        episode = service.select(show.id, record_play=True)
        if episode is None:
            raise ServiceUnavailableError(
                "No playable cached podcast episode is available; run a refresh first"
            )
        intro, audio = asterisk_paths(show.id, episode)
        print(f"Show: {show.name}")
        print(f"Episode: {episode.title}")
        print(f"Intro: {intro}")
        print(f"Audio: {audio}")
        return 0
    raise ConfigurationError(f"Unsupported podcast action: {action}")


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


def _duration_text(seconds: int | None) -> str:
    if seconds is None:
        return "unknown"
    minutes, remainder = divmod(seconds, 60)
    return f"{minutes}m {remainder:02d}s"


def run_stories(config: PartyWireConfig, args: argparse.Namespace, logger: object) -> int:
    log = service_logger(logger, "stories")
    flags = [args.refresh, args.list, args.status]
    if sum(bool(value) for value in flags) > 1:
        raise ConfigurationError("Only one stories mode may be selected")
    action = (
        "refresh"
        if args.refresh
        else "list"
        if args.list
        else "status"
        if args.status
        else args.action
    )
    publisher = None
    if action in {"refresh", "init"}:
        publisher = AudioPublisher(create_tts_provider(config.tts), SoxConverter(), log)
    service = StoriesService(config, publisher, log)
    service.library.initialize()

    if action == "init":
        if args.item_id is not None:
            raise ConfigurationError("partywire stories init does not accept an ID")
        service.ensure_runtime()
        return 0

    if action == "refresh":
        if args.item_id is not None:
            raise ConfigurationError("partywire stories refresh does not accept an ID")
        result = service.refresh()
        print(
            f"Discovered {result.discovered}; accepted {result.accepted}; "
            f"rejected {result.rejected}; duplicates {result.duplicates}; "
            f"imported {result.imported}; failures {result.failures}; "
            f"storage skips {result.storage_skips}."
        )
        return 0 if result.success else 1
    if action == "list":
        for item in service.library.list_items("stories"):
            state = "enabled" if item.enabled else "disabled"
            playable = (
                "ready"
                if item.audio_filename
                and valid_story_audio(item, service.audio_dir / item.audio_filename)
                else "missing"
            )
            print(
                f"{item.id:06d}\t{state}\t{playable}\t"
                f"{_duration_text(item.duration_seconds)}\t{item.full_text}"
            )
        return 0
    if action in {"enable", "disable"}:
        if not args.item_id or args.item_id < 1:
            raise ConfigurationError(f"partywire stories {action} requires a positive story ID")
        enabled = action == "enable"
        if not service.library.set_enabled("stories", args.item_id, enabled):
            raise ServiceUnavailableError(f"Story {args.item_id:06d} was not found")
        print(f"Story {args.item_id:06d} {'enabled' if enabled else 'disabled'}")
        return 0
    if action == "info":
        if not args.item_id or args.item_id < 1:
            raise ConfigurationError("partywire stories info requires a positive story ID")
        item = service.library.get_item("stories", args.item_id)
        if item is None:
            raise ServiceUnavailableError(f"Story {args.item_id:06d} was not found")
        print(f"ID: {item.id}")
        print(f"Title: {item.full_text}")
        print(f"Author: {item.author or 'Unknown'}")
        print(f"Narrator: {item.narrator or 'Unknown'}")
        print(f"Collection: {item.collection or 'Unknown'}")
        print(f"Duration: {_duration_text(item.duration_seconds)}")
        print(f"Source: {item.source}")
        print(f"Enabled: {'yes' if item.enabled else 'no'}")
        print(f"Played: {item.play_count} times")
        audio_ok = bool(
            item.audio_filename
            and valid_story_audio(item, service.audio_dir / item.audio_filename)
        )
        print(f"Audio: {'OK' if audio_ok else 'missing'}")
        print(f"Source page: {item.source_page_url or 'Unknown'}")
        return 0
    if action == "play-next":
        if args.item_id is not None:
            raise ConfigurationError("partywire stories play-next does not accept an ID")
        _, story = asterisk_story_paths(service.select())
        print(story)
        return 0
    if args.item_id is not None:
        raise ConfigurationError("A story ID requires info, enable, or disable")
    storage = service.storage_stats()
    stats = service.library.stats("stories")
    print(f"Dial-a-Story: {'enabled' if service.enabled else 'disabled'}")
    print(
        f"Stories: {stats.total}; playable: {service.playable_count()}; "
        f"disabled: {stats.total - stats.enabled}"
    )
    print(f"Source media: {format_bytes(storage.source_bytes)}")
    print(f"Telephone audio: {format_bytes(storage.telephone_bytes)}")
    print(
        f"Library limit: {format_bytes(storage.library_bytes)} / "
        f"{format_bytes(storage.limit_bytes)}"
    )
    print(
        f"Disk free: {format_bytes(storage.disk_free_bytes)} "
        f"(reserve {format_bytes(storage.minimum_free_bytes)})"
    )
    return 0


def run_service(config: PartyWireConfig, args: argparse.Namespace, logger: object) -> int:
    if args.command == "operator":
        operator = load_operator_config(config)
        if args.action == "status":
            print(f"{operator.name} operator: {'enabled' if operator.enabled else 'disabled'}")
            print(f"Webhook: {operator.bind_host}:{operator.bind_port}{operator.webhook_path}")
            print(f"Directory entries: {len(operator.directory)}")
            print(f"Routable services: {len(operator.services)}")
            return 0
        log = service_logger(logger, "operator")
        publisher = AudioPublisher(create_tts_provider(config.tts), SoxConverter(), log)
        output = config.system.audio_dir / "operator-unavailable.ulaw"
        publisher.publish(
            "The Party Wire operator is temporarily unavailable. Please try again later.",
            output,
        )
        print(f"Operator fallback prompt: {output}")
        return 0
    if args.command == "jokes":
        return run_jokes(config, args, logger)
    if args.command == "stories":
        return run_stories(config, args, logger)
    if args.command == "podcasts":
        return run_podcasts(config, args, logger)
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

    read_only_podcast = args.command == "podcasts" and args.podcast_action in {
        "list", "status", "episodes", "info"
    }
    read_only_operator = args.command == "operator" and args.action == "status"
    if read_only_podcast or read_only_operator:
        logger = logging.getLogger("partywire.read-only")
    else:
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
