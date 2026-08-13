"""Fast, local Asterisk AGI adapter for Dial-a-Joke selection."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import TextIO

import yaml

from partywire.content import ContentLibrary
from partywire.services.jokes import asterisk_playback_path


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


def _select_playback_path() -> str:
    """Read only selector settings, then select from already-generated local content."""
    config_path = Path(
        os.environ.get("PARTYWIRE_CONFIG", "/opt/partywire/config/services.yaml")
    )
    with config_path.open("r", encoding="utf-8") as handle:
        document = yaml.safe_load(handle) or {}
    system = document.get("system", {})
    settings = document.get("services", {}).get("jokes", {})
    if not isinstance(system, dict) or not isinstance(settings, dict):
        return ""
    if settings.get("enabled") is not True:
        return ""
    recent_count = int(settings.get("recent_exclusion_count", 10))
    if not 0 <= recent_count <= 100:
        return ""
    temp_dir = Path(str(system.get("temp_dir", "/opt/partywire/cache")))
    audio_dir = Path(str(system.get("audio_dir", "/opt/partywire/audio/generated")))
    if not temp_dir.is_absolute() or not audio_dir.is_absolute():
        return ""
    library = ContentLibrary(temp_dir / "jokes" / "library.sqlite3")
    item = library.select(
        "jokes",
        recent_exclusion_count=recent_count,
        audio_root=audio_dir / "jokes",
        record_play=True,
    )
    return asterisk_playback_path(item) if item is not None else ""


def run_agi(stdin: TextIO = sys.stdin, stdout: TextIO = sys.stdout) -> int:
    _read_agi_environment(stdin)
    playback_path = ""
    try:
        playback_path = _select_playback_path()
    except Exception as exc:
        print(f"partywire-joke-agi: {exc}", file=sys.stderr)

    # The value is constructed only from a validated numeric filename.
    stdout.write(f'SET VARIABLE PARTYWIRE_JOKE "{playback_path}"\n')
    stdout.flush()
    stdin.readline()  # Consume Asterisk's response when present.
    return 0


def main() -> int:
    return run_agi()


if __name__ == "__main__":
    raise SystemExit(main())
