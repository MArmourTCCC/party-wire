"""Local text-to-speech providers."""

from __future__ import annotations

import subprocess
import sys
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
        _validate_wave(output_path, "eSpeak NG")
        return output_path


class PiperProvider(TTSProvider):
    def __init__(
        self,
        model_path: Path,
        length_scale: float = 1.0,
        python_executable: str | None = None,
        fallback_model_path: Path | None = None,
    ) -> None:
        self.model_path = model_path
        self.length_scale = length_scale
        self.python_executable = python_executable or sys.executable
        self.fallback_model_path = fallback_model_path

    def synthesize(self, text: str, output_path: Path) -> Path:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        model_path = self._resolve_model_path()
        config_path = model_path.with_suffix(model_path.suffix + ".json")

        command = [
            self.python_executable,
            "-m",
            "piper",
            "-m",
            str(model_path),
            "-c",
            str(config_path),
            "--length-scale",
            str(self.length_scale),
            "-f",
            str(output_path),
            "--",
            text,
        ]
        try:
            result = subprocess.run(
                command,
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                timeout=120,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            output_path.unlink(missing_ok=True)
            raise TTSError(f"Could not run Piper: {exc}") from exc
        if result.returncode != 0:
            output_path.unlink(missing_ok=True)
            detail = result.stderr.strip() or f"exit status {result.returncode}"
            raise TTSError(f"Piper synthesis failed: {detail}")
        _validate_wave(output_path, "Piper")
        return output_path

    def _resolve_model_path(self) -> Path:
        candidates = [self.model_path]
        if self.fallback_model_path and self.fallback_model_path != self.model_path:
            candidates.append(self.fallback_model_path)
        for candidate in candidates:
            config_path = candidate.with_suffix(candidate.suffix + ".json")
            if candidate.is_file() and config_path.is_file():
                return candidate

        expected = ", ".join(str(path) for path in candidates)
        raise TTSError(f"No complete Piper voice model found; expected one of: {expected}")


def _validate_wave(output_path: Path, provider_name: str) -> None:
    if not output_path.is_file() or output_path.stat().st_size == 0:
        output_path.unlink(missing_ok=True)
        raise TTSError(f"{provider_name} produced no audio")
    with output_path.open("rb") as audio_file:
        header = audio_file.read(12)
    if len(header) < 12 or header[:4] != b"RIFF" or header[8:12] != b"WAVE":
        output_path.unlink(missing_ok=True)
        raise TTSError(f"{provider_name} produced an invalid WAV file")


def create_tts_provider(config: TTSConfig) -> TTSProvider:
    if config.provider in {"espeak", "espeak-ng"}:
        return EspeakNGProvider(voice=config.voice, rate=config.rate)
    if config.provider == "piper":
        if config.model_dir is None:
            raise TTSError("Piper requires tts.model_dir")
        return PiperProvider(
            model_path=config.model_dir / f"{config.voice}.onnx",
            length_scale=config.length_scale,
            fallback_model_path=(
                config.model_dir / f"{config.fallback_voice}.onnx"
                if config.fallback_voice
                else None
            ),
        )
    raise TTSError(f"Unsupported TTS provider: {config.provider}")
