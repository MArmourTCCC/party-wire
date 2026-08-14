"""Fast, local Asterisk AGI adapter for Kids Podcast Line selection."""

from __future__ import annotations

import os
import random
import sys
from pathlib import Path
from typing import TextIO

import yaml

from partywire.services.podcasts import (
    DIRECT_EXTENSION_RE,
    MENU_DIGIT_RE,
    PodcastLibrary,
    SHOW_ID_RE,
    asterisk_paths,
)


def _read_agi_environment(stream: TextIO) -> dict[str, str]:
    environment: dict[str, str] = {}
    for raw_line in stream:
        line = raw_line.rstrip("\r\n")
        if not line:
            break
        key, separator, value = line.partition(":")
        if separator:
            environment[key.strip()] = value.strip()
    return environment


def _safe_value(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\r", " ").replace("\n", " ")


def _select(selector: str | None) -> tuple[str, str, str, str]:
    """Select only from preprocessed local files; never initialize refresh clients."""
    config_path = Path(os.environ.get("PARTYWIRE_CONFIG", "/opt/partywire/config/services.yaml"))
    with config_path.open("r", encoding="utf-8") as handle:
        document = yaml.safe_load(handle) or {}
    system = document.get("system", {})
    settings = document.get("services", {}).get("podcasts", {})
    shows = settings.get("shows", {}) if isinstance(settings, dict) else {}
    if not (
        isinstance(system, dict)
        and isinstance(settings, dict)
        and isinstance(shows, dict)
    ):
        return "", "", "", ""
    if settings.get("enabled") is not True:
        return "", "", "", ""
    multi_show_mode = settings.get("multi_show_mode", "menu")
    if multi_show_mode not in {"menu", "random"}:
        return "", "", "", ""
    temp_dir = Path(str(system.get("temp_dir", "/opt/partywire/cache")))
    audio_dir = Path(str(system.get("audio_dir", "/opt/partywire/audio/generated")))
    if not temp_dir.is_absolute() or not audio_dir.is_absolute():
        return "", "", "", ""
    try:
        recent_count = int(settings.get("recent_exclusion_count", 5))
    except (TypeError, ValueError):
        return "", "", "", ""
    if not 0 <= recent_count <= 100:
        return "", "", "", ""
    library = PodcastLibrary(temp_dir / "podcasts" / "library.sqlite3")
    enabled_shows = [
        (str(show_id), show)
        for show_id, show in shows.items()
        if (
            SHOW_ID_RE.fullmatch(str(show_id))
            and isinstance(show, dict)
            and show.get("enabled") is True
        )
    ]
    if not enabled_shows:
        return "", "", "", ""
    menu = ""
    show_id = ""
    if selector is None:
        if len(enabled_shows) == 1:
            show_id = enabled_shows[0][0]
        elif multi_show_mode == "random":
            playable_show_ids = [
                configured_id
                for configured_id, _ in enabled_shows
                if library.select(
                    configured_id,
                    recent_exclusion_count=recent_count,
                    audio_root=audio_dir / "podcasts" / configured_id,
                    record_play=False,
                )
                is not None
            ]
            if not playable_show_ids:
                return "", "", "", ""
            show_id = random.choice(playable_show_ids)
        else:
            digits = [str(show.get("menu_digit", "")).strip() for _, show in enabled_shows]
            extensions = [
                str(show.get("direct_extension", "")).strip()
                for _, show in enabled_shows
            ]
            if (
                any(not MENU_DIGIT_RE.fullmatch(digit) for digit in digits)
                or len(digits) != len(set(digits))
                or any(
                    not DIRECT_EXTENSION_RE.fullmatch(extension)
                    for extension in extensions
                )
                or len(extensions) != len(set(extensions))
            ):
                return "", "", "", ""
            menu_file = audio_dir / "podcasts-menu.ulaw"
            if menu_file.is_file() and menu_file.stat().st_size > 0:
                menu = "partywire/podcasts-menu"
            return menu, "", "", ""
    elif selector.startswith("digit:"):
        digit = selector.removeprefix("digit:")
        if not MENU_DIGIT_RE.fullmatch(digit):
            return "", "", "", ""
        matches = [
            configured_id
            for configured_id, show in enabled_shows
            if str(show.get("menu_digit", "")).strip() == digit
        ]
        if len(matches) != 1:
            return "", "", "", ""
        show_id = matches[0]
    elif selector.startswith("extension:"):
        extension = selector.removeprefix("extension:")
        if not DIRECT_EXTENSION_RE.fullmatch(extension):
            return "", "", "", ""
        matches = [
            configured_id
            for configured_id, show in enabled_shows
            if str(show.get("direct_extension", "")).strip() == extension
        ]
        if len(matches) != 1:
            return "", "", "", ""
        show_id = matches[0]
    else:
        show_id = selector
    show = shows.get(show_id)
    if (
        not SHOW_ID_RE.fullmatch(show_id)
        or not isinstance(show, dict)
        or show.get("enabled") is not True
    ):
        return "", "", "", ""
    episode = library.select(
        show_id,
        recent_exclusion_count=recent_count,
        audio_root=audio_dir / "podcasts" / show_id,
        record_play=True,
    )
    if episode is None:
        return "", "", "", ""
    intro, audio = asterisk_paths(show_id, episode)
    return menu, intro, audio, episode.title


def _set_variable(stdin: TextIO, stdout: TextIO, name: str, value: str) -> None:
    stdout.write(f'SET VARIABLE {name} "{_safe_value(value)}"\n')
    stdout.flush()
    stdin.readline()


def run_agi(
    argv: list[str] | None = None,
    stdin: TextIO = sys.stdin,
    stdout: TextIO = sys.stdout,
) -> int:
    _read_agi_environment(stdin)
    arguments = list(argv if argv is not None else sys.argv[1:])
    selector = arguments[0] if arguments else None
    menu = intro = audio = title = ""
    try:
        menu, intro, audio, title = _select(selector)
    except Exception as exc:
        print(f"partywire-podcast-agi: {exc}", file=sys.stderr)
    _set_variable(stdin, stdout, "PARTYWIRE_PODCAST_MENU", menu)
    _set_variable(stdin, stdout, "PARTYWIRE_PODCAST_INTRO", intro)
    _set_variable(stdin, stdout, "PARTYWIRE_PODCAST_EPISODE", audio)
    _set_variable(stdin, stdout, "PARTYWIRE_PODCAST_TITLE", title)
    return 0


def main() -> int:
    return run_agi()


if __name__ == "__main__":
    raise SystemExit(main())
