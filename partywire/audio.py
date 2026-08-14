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


def valid_wave(path: Path) -> bool:
    """Return whether a path contains a readable, non-empty PCM WAV."""
    try:
        if not path.is_file() or path.stat().st_size == 0:
            return False
        with wave.open(str(path), "rb") as audio:
            return (
                audio.getnchannels() > 0
                and audio.getsampwidth() > 0
                and audio.getframerate() > 0
                and audio.getnframes() > 0
            )
    except (OSError, EOFError, wave.Error):
        return False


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

    def convert_long_form(
        self,
        input_path: Path,
        output_path: Path,
        *,
        ffmpeg_executable: str = "ffmpeg",
    ) -> None:
        """Decode prerecorded media reliably, then create telephone-ready audio."""
        decoded_path = output_path.with_name(f".{output_path.stem}-decoded.wav")
        decode_command = [
            ffmpeg_executable,
            "-nostdin",
            "-v",
            "error",
            "-y",
            "-i",
            str(input_path),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "48000",
            "-c:a",
            "pcm_s16le",
            str(decoded_path),
        ]
        try:
            decode_result = subprocess.run(
                decode_command,
                check=False,
                capture_output=True,
                text=True,
                timeout=1800,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise AudioError(f"Could not decode long-form audio with FFmpeg: {exc}") from exc
        if decode_result.returncode != 0:
            detail = decode_result.stderr.strip() or f"exit status {decode_result.returncode}"
            decoded_path.unlink(missing_ok=True)
            raise AudioError(f"Long-form FFmpeg decoding failed: {detail}")
        if not decoded_path.is_file() or decoded_path.stat().st_size == 0:
            decoded_path.unlink(missing_ok=True)
            raise AudioError("FFmpeg produced empty long-form audio")

        command = [
            self.executable,
            str(decoded_path),
            "-r",
            "8000",
            "-c",
            "1",
            "-e",
            "mu-law",
            "-t",
            "ul",
            str(output_path),
            "gain",
            "-n",
            "-3",
        ]
        try:
            result = subprocess.run(
                command,
                check=False,
                capture_output=True,
                text=True,
                timeout=1800,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise AudioError(f"Could not convert long-form audio with SoX: {exc}") from exc
        finally:
            decoded_path.unlink(missing_ok=True)
        if result.returncode != 0:
            detail = result.stderr.strip() or f"exit status {result.returncode}"
            raise AudioError(f"Long-form SoX conversion failed: {detail}")

    def concatenate(
        self,
        input_paths: list[Path],
        output_path: Path,
        *,
        pauses_seconds: list[float],
        leading_silence_seconds: float = 0,
        trailing_silence_seconds: float = 0,
    ) -> None:
        """Join WAV segments with independently sized silence intervals."""
        if not input_paths:
            raise AudioError("At least one audio segment is required")
        if len(pauses_seconds) != len(input_paths) - 1:
            raise AudioError("Audio pause count must be one less than the segment count")
        durations = [
            leading_silence_seconds,
            *pauses_seconds,
            trailing_silence_seconds,
        ]
        if any(duration < 0 for duration in durations):
            raise AudioError("Audio silence durations cannot be negative")
        silence_paths: list[Path] = []
        try:
            with wave.open(str(input_paths[0]), "rb") as source:
                channels = source.getnchannels()
                sample_width = source.getsampwidth()
                sample_rate = source.getframerate()

            def silence_file(duration: float, index: int) -> Path | None:
                if duration <= 0:
                    return None
                silence_path = output_path.with_name(
                    f".{output_path.stem}-silence-{index}.wav"
                )
                frame_count = max(1, int(sample_rate * duration))
                with wave.open(str(silence_path), "wb") as silence:
                    silence.setnchannels(channels)
                    silence.setsampwidth(sample_width)
                    silence.setframerate(sample_rate)
                    silence.writeframes(
                        b"\x00" * frame_count * channels * sample_width
                    )
                silence_paths.append(silence_path)
                return silence_path

            command = [self.executable]
            leading_path = silence_file(leading_silence_seconds, 0)
            if leading_path:
                command.append(str(leading_path))
            for index, input_path in enumerate(input_paths):
                if index:
                    pause_path = silence_file(pauses_seconds[index - 1], index)
                    if pause_path:
                        command.append(str(pause_path))
                command.append(str(input_path))
            trailing_path = silence_file(
                trailing_silence_seconds, len(input_paths) + 1
            )
            if trailing_path:
                command.append(str(trailing_path))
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
            for silence_path in silence_paths:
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
    def __init__(
        self,
        tts_provider: object,
        converter: SoxConverter,
        logger: logging.Logger,
    ) -> None:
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

    def prepare_speech(
        self, text: str, destination: Path, *, label: str = "shared"
    ) -> Path:
        """Atomically synthesize and persist a reusable WAV segment."""
        if valid_wave(destination):
            self.logger.info("Reusing cached %s speech", label)
            return destination
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(
            prefix=f".{destination.stem}-", dir=destination.parent
        ) as workspace:
            speech_path = Path(workspace) / destination.name
            self.logger.info("Generating cached %s speech", label)
            self.tts_provider.synthesize(text, speech_path)
            if not valid_wave(speech_path):
                raise AudioError(f"TTS produced invalid reusable {label} speech")
            atomic_publish(speech_path, destination)
        return destination

    def publish_segments(
        self, texts: list[str], destination: Path, *, pause_seconds: float = 1.35
    ) -> Path:
        """Publish phrases with one consistent pause between each pair."""
        return self.publish_sequence(
            texts,
            destination,
            pauses_seconds=[pause_seconds] * max(0, len(texts) - 1),
        )

    def publish_sequence(
        self,
        texts: list[str],
        destination: Path,
        *,
        pauses_seconds: list[float],
        leading_silence_seconds: float = 0,
        trailing_silence_seconds: float = 0,
        prepared_segments: dict[int, Path] | None = None,
    ) -> Path:
        """Publish speech with configurable opening, internal, and closing timing."""
        if not texts:
            raise AudioError("No speech segments were provided")
        if len(pauses_seconds) != len(texts) - 1:
            raise AudioError("Audio pause count must be one less than the segment count")
        prepared = prepared_segments or {}
        invalid_indexes = [index for index in prepared if not 0 <= index < len(texts)]
        if invalid_indexes:
            raise AudioError("Prepared speech segment index is out of range")
        for index, path in prepared.items():
            if not valid_wave(path):
                raise AudioError(
                    f"Prepared speech segment {index + 1} is missing or invalid: {path}"
                )
        if (
            len(texts) == 1
            and leading_silence_seconds == 0
            and trailing_silence_seconds == 0
            and not prepared
        ):
            return self.publish(texts[0], destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(
            prefix=f".{destination.stem}-", dir=destination.parent
        ) as workspace:
            work_dir = Path(workspace)
            speech_paths: list[Path] = []
            for index, text in enumerate(texts):
                if index in prepared:
                    self.logger.info(
                        "Reusing prepared speech segment %d of %d",
                        index + 1,
                        len(texts),
                    )
                    speech_paths.append(prepared[index])
                    continue
                speech_path = work_dir / f"speech-{index}.wav"
                self.logger.info("Generating speech segment %d of %d", index + 1, len(texts))
                self.tts_provider.synthesize(text, speech_path)
                speech_paths.append(speech_path)
            joined_path = work_dir / "joined.wav"
            converted_path = work_dir / destination.name
            self.logger.info(
                "Joining %d speech segments with configured silence", len(texts)
            )
            self.converter.concatenate(
                speech_paths,
                joined_path,
                pauses_seconds=pauses_seconds,
                leading_silence_seconds=leading_silence_seconds,
                trailing_silence_seconds=trailing_silence_seconds,
            )
            self.logger.info("Converting speech to 8 kHz mono G.711 mu-law")
            self.converter.convert(joined_path, converted_path)
            atomic_publish(converted_path, destination)
        self.logger.info("Published audio to %s", destination)
        return destination
