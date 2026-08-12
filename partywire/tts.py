"""Local text-to-speech providers."""

from __future__ import annotations

import subprocess
from abc import ABC, abstractmethod
from pathlib import Path

from partywire.config import TTSConfig


class TTSError(RuntimeError):
    """Raised when text-to-speech synthesis fails."""


class TTSProvider(ABC):
    @abstractmethod
    def synthesize(self, text: str, output_path: Path) -> Path:
        """Synthesize text to an intermediate audio file."""


class EspeakNGProvider(TTSProvider):
    def __init__(self, voice: str = "en-us", rate: int = 150, executable: str = "espeak-ng"):
        self.voice = voice
        self.rate = rate
        self.executable = executable

    def synthesize(self, text: str, output_path: Path) -> Path:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        # eSpeak NG's --stdin behavior varies between packaged builds. Passing
        # this short, generated announcement as one argument is reliable and is
        # safe because subprocess never invokes a shell.
        spoken_text = text if not text.startswith("-") else f" {text}"
        command = [
            self.executable,
            "-v",
            self.voice,
            "-s",
            str(self.rate),
            "-w",
            str(output_path),
            spoken_text,
        ]
        try:
            result = subprocess.run(
                command,
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                timeout=60,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            output_path.unlink(missing_ok=True)
            raise TTSError(f"Could not run eSpeak NG: {exc}") from exc
        if result.returncode != 0:
            output_path.unlink(missing_ok=True)
            detail = result.stderr.strip()
            raise TTSError(f"eSpeak NG synthesis failed: {detail}")
        if not output_path.is_file() or output_path.stat().st_size == 0:
            raise TTSError("eSpeak NG produced no audio")
        with output_path.open("rb") as audio_file:
            header = audio_file.read(12)
        if len(header) < 12 or header[:4] != b"RIFF" or header[8:12] != b"WAVE":
            output_path.unlink(missing_ok=True)
            raise TTSError("eSpeak NG produced an invalid WAV file")
        return output_path


def create_tts_provider(config: TTSConfig) -> TTSProvider:
    if config.provider in {"espeak", "espeak-ng"}:
        return EspeakNGProvider(voice=config.voice, rate=config.rate)
    raise TTSError(f"Unsupported TTS provider: {config.provider}")
