from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from partywire.tts import EspeakNGProvider, TTSError


def test_espeak_writes_wave_directly_and_passes_text_without_a_shell(
    tmp_path: Path, monkeypatch
) -> None:
    output_path = tmp_path / "speech.wav"
    observed: dict[str, object] = {}

    def fake_run(command, **kwargs):
        observed["command"] = command
        wave_path = Path(command[command.index("-w") + 1])
        wave_path.write_bytes(b"RIFF\x24\x00\x00\x00WAVEaudio")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr("partywire.tts.subprocess.run", fake_run)
    provider = EspeakNGProvider()

    assert provider.synthesize("Weather report", output_path) == output_path
    assert observed["command"][-1] == "Weather report"
    assert observed["command"][1:5] == ["-v", "en-us", "-s", "150"]
    assert "--voice" not in observed["command"]
    assert "--speed" not in observed["command"]
    assert "--stdin" not in observed["command"]
    assert "--stdout" not in observed["command"]
    assert output_path.read_bytes().startswith(b"RIFF")


def test_espeak_text_cannot_be_treated_as_an_option(tmp_path: Path, monkeypatch) -> None:
    output_path = tmp_path / "speech.wav"
    observed: dict[str, object] = {}

    def fake_run(command, **kwargs):
        observed["command"] = command
        wave_path = Path(command[command.index("-w") + 1])
        wave_path.write_bytes(b"RIFF\x24\x00\x00\x00WAVEaudio")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr("partywire.tts.subprocess.run", fake_run)

    EspeakNGProvider().synthesize("--help is not an option", output_path)

    assert observed["command"][-1] == " --help is not an option"


def test_espeak_invalid_wave_is_rejected_and_removed(tmp_path: Path, monkeypatch) -> None:
    output_path = tmp_path / "speech.wav"

    def fake_run(command, **kwargs):
        wave_path = Path(command[command.index("-w") + 1])
        wave_path.write_bytes(b"not a wave file")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr("partywire.tts.subprocess.run", fake_run)

    with pytest.raises(TTSError, match="invalid WAV"):
        EspeakNGProvider().synthesize("Weather report", output_path)

    assert not output_path.exists()
