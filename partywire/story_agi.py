"""Fast, local Asterisk AGI adapter for Dial-a-Story selection."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import TextIO

import yaml

from partywire.content import ContentLibrary
from partywire.services.stories import asterisk_story_paths, valid_story_audio


def _read_agi_environment(stream: TextIO) -> None:
    for raw_line in stream:
        if not raw_line.rstrip("\r\n"):
            break


def _select_playback_paths() -> tuple[str, str]:
    config_path = Path(
        os.environ.get("PARTYWIRE_CONFIG", "/opt/partywire/config/services.yaml")
    )
    with config_path.open("r", encoding="utf-8") as handle:
        document = yaml.safe_load(handle) or {}
    system = document.get("system", {})
    settings = document.get("services", {}).get("stories", {})
    if not isinstance(system, dict) or not isinstance(settings, dict):
        return "", ""
    if settings.get("enabled") is not True:
        return "", ""
    recent_count = int(settings.get("recent_exclusion_count", 20))
    if not 0 <= recent_count <= 500:
        return "", ""
    temp_dir = Path(str(system.get("temp_dir", "/opt/partywire/cache")))
    audio_dir = Path(str(system.get("audio_dir", "/opt/partywire/audio/generated")))
    if not temp_dir.is_absolute() or not audio_dir.is_absolute():
        return "", ""
    library = ContentLibrary(temp_dir / "stories" / "library.sqlite3")
    item = library.select(
        "stories",
        recent_exclusion_count=recent_count,
        audio_root=audio_dir / "stories",
        record_play=True,
        audio_validator=valid_story_audio,
    )
    if item is None:
        return "", ""
    intro, story = asterisk_story_paths(item)
    if item.intro_filename and not (audio_dir / "stories" / item.intro_filename).is_file():
        intro = ""
    return intro, story


def run_agi(stdin: TextIO = sys.stdin, stdout: TextIO = sys.stdout) -> int:
    _read_agi_environment(stdin)
    intro = story = ""
    try:
        intro, story = _select_playback_paths()
    except Exception as exc:
        print(f"partywire-story-agi: {exc}", file=sys.stderr)
    for variable, value in (
        ("PARTYWIRE_STORY_INTRO", intro),
        ("PARTYWIRE_STORY", story),
    ):
        stdout.write(f'SET VARIABLE {variable} "{value}"\n')
        stdout.flush()
        stdin.readline()
    return 0


def main() -> int:
    return run_agi()


if __name__ == "__main__":
    raise SystemExit(main())
