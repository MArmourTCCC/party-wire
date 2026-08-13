"""Asterisk audio conversion and atomic publishing."""

from __future__ import annotations

import logging
import os
import subprocess
import tempfile
import wave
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

    def concatenate(
        self, input_paths: list[Path], output_path: Path, *, pause_seconds: float
    ) -> None:
        """Join WAV segments with PCM silence between them."""
        if len(input_paths) < 2:
            raise AudioError("At least two audio segments are required")
        silence_path = output_path.with_name(f".{output_path.stem}-silence.wav")
        try:
            with wave.open(str(input_paths[0]), "rb") as source:
                channels = source.getnchannels()
                sample_width = source.getsampwidth()
                sample_rate = source.getframerate()
            frame_count = max(1, int(sample_rate * pause_seconds))
            with wave.open(str(silence_path), "wb") as silence:
                silence.setnchannels(channels)
                silence.setsampwidth(sample_width)
                silence.setframerate(sample_rate)
                silence.writeframes(b"\x00" * frame_count * channels * sample_width)

            command = [self.executable]
            for index, input_path in enumerate(input_paths):
                if index:
                    command.append(str(silence_path))
                command.append(str(input_path))
            command.append(str(output_path))
            result = subprocess.run(
                command,
                check=False,
                capture_output=True,
                text=True,
                timeout=60,
            )
        except (OSError, subprocess.TimeoutExpired, wave.Error) as exc:
            raise AudioError(f"Could not concatenate speech segments: {exc}") from exc
        finally:
            silence_path.unlink(missing_ok=True)
        if result.returncode != 0:
            detail = result.stderr.strip() or f"exit status {result.returncode}"
            raise AudioError(f"SoX concatenation failed: {detail}")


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

    def publish_segments(
        self, texts: list[str], destination: Path, *, pause_seconds: float = 1.35
    ) -> Path:
        """Synthesize separate phrases, join them with silence, and publish atomically."""
        if len(texts) < 2:
            if not texts:
                raise AudioError("No speech segments were provided")
            return self.publish(texts[0], destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(
            prefix=f".{destination.stem}-", dir=destination.parent
        ) as workspace:
            work_dir = Path(workspace)
            speech_paths: list[Path] = []
            for index, text in enumerate(texts):
                speech_path = work_dir / f"speech-{index}.wav"
                self.logger.info("Generating speech segment %d of %d", index + 1, len(texts))
                self.tts_provider.synthesize(text, speech_path)
                speech_paths.append(speech_path)
            joined_path = work_dir / "joined.wav"
            converted_path = work_dir / destination.name
            self.logger.info("Joining speech with %.2f seconds of silence", pause_seconds)
            self.converter.concatenate(
                speech_paths, joined_path, pause_seconds=pause_seconds
            )
            self.logger.info("Converting speech to 8 kHz mono G.711 mu-law")
            self.converter.convert(joined_path, converted_path)
            atomic_publish(converted_path, destination)
        self.logger.info("Published audio to %s", destination)
        return destination
