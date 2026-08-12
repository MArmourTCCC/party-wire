"""Asterisk audio conversion and atomic publishing."""

from __future__ import annotations

import logging
import os
import subprocess
import tempfile
from pathlib import Path


class AudioError(RuntimeError):
    """Raised when speech audio cannot be converted or published."""


class SoxConverter:
    """Convert input audio to raw 8 kHz, mono G.711 mu-law."""

    def __init__(self, executable: str = "sox") -> None:
        self.executable = executable

    def convert(self, input_path: Path, output_path: Path) -> None:
        command = [
            self.executable,
            str(input_path),
            "-r",
            "8000",
            "-c",
            "1",
            "-e",
            "mu-law",
            "-t",
            "ul",
            str(output_path),
        ]
        try:
            result = subprocess.run(
                command,
                check=False,
                capture_output=True,
                text=True,
                timeout=60,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise AudioError(f"Could not run SoX: {exc}") from exc
        if result.returncode != 0:
            detail = result.stderr.strip() or f"exit status {result.returncode}"
            raise AudioError(f"SoX conversion failed: {detail}")


def atomic_publish(source: Path, destination: Path) -> None:
    """Atomically replace destination with a validated, fully-written file."""
    if not source.is_file() or source.stat().st_size == 0:
        raise AudioError(f"Generated audio is empty or missing: {source}")
    destination.parent.mkdir(parents=True, exist_ok=True)

    with source.open("rb") as handle:
        os.fsync(handle.fileno())
    os.chmod(source, 0o644)
    try:
        os.replace(source, destination)
    except OSError as exc:
        raise AudioError(f"Could not publish {destination}: {exc}") from exc

    directory_fd = os.open(destination.parent, os.O_RDONLY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)


class AudioPublisher:
    def __init__(self, tts_provider: object, converter: SoxConverter, logger: logging.Logger) -> None:
        self.tts_provider = tts_provider
        self.converter = converter
        self.logger = logger

    def publish(self, text: str, destination: Path) -> Path:
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(
            prefix=f".{destination.stem}-", dir=destination.parent
        ) as workspace:
            work_dir = Path(workspace)
            speech_path = work_dir / "speech.wav"
            converted_path = work_dir / destination.name
            self.logger.info("Generating speech with local TTS")
            self.tts_provider.synthesize(text, speech_path)
            self.logger.info("Converting speech to 8 kHz mono G.711 mu-law")
            self.converter.convert(speech_path, converted_path)
            atomic_publish(converted_path, destination)
        self.logger.info("Published audio to %s", destination)
        return destination
