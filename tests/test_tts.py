from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from partywire.config import TTSConfig
from partywire.tts import EspeakNGProvider, PiperProvider, TTSError, create_tts_provider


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


def test_piper_uses_configured_model_and_writes_wave(tmp_path: Path, monkeypatch) -> None:
    model_path = tmp_path / "voices" / "en_US-lessac-medium.onnx"
    model_path.parent.mkdir()
    model_path.write_bytes(b"model")
    model_path.with_suffix(".onnx.json").write_text("{}", encoding="utf-8")
    output_path = tmp_path / "speech.wav"
    observed: dict[str, object] = {}

    def fake_run(command, **kwargs):
        observed["command"] = command
        wave_path = Path(command[command.index("-f") + 1])
        wave_path.write_bytes(b"RIFF\x24\x00\x00\x00WAVEaudio")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr("partywire.tts.subprocess.run", fake_run)
    provider = PiperProvider(model_path, length_scale=1.1, python_executable="python-test")

    assert provider.synthesize("Weather report", output_path) == output_path
    assert observed["command"] == [
        "python-test",
        "-m",
        "piper",
        "-m",
        str(model_path),
        "-c",
        str(model_path.with_suffix(".onnx.json")),
        "--length-scale",
        "1.1",
        "-f",
        str(output_path),
        "--",
        "Weather report",
    ]


def test_piper_rejects_missing_model(tmp_path: Path) -> None:
    provider = PiperProvider(tmp_path / "missing.onnx")

    with pytest.raises(TTSError, match="No complete Piper voice model found"):
        provider.synthesize("Weather report", tmp_path / "speech.wav")


def test_piper_uses_complete_fallback_when_configured_model_is_missing(
    tmp_path: Path, monkeypatch
) -> None:
    primary_path = tmp_path / "voices" / "missing.onnx"
    fallback_path = tmp_path / "voices" / "fallback.onnx"
    fallback_path.parent.mkdir()
    fallback_path.write_bytes(b"model")
    fallback_path.with_suffix(".onnx.json").write_text("{}", encoding="utf-8")
    output_path = tmp_path / "speech.wav"
    observed: dict[str, object] = {}

    def fake_run(command, **kwargs):
        observed["command"] = command
        Path(command[command.index("-f") + 1]).write_bytes(
            b"RIFF\x24\x00\x00\x00WAVEaudio"
        )
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr("partywire.tts.subprocess.run", fake_run)
    provider = PiperProvider(primary_path, fallback_model_path=fallback_path)

    provider.synthesize("Weather report", output_path)

    assert observed["command"][observed["command"].index("-m", 2) + 1] == str(
        fallback_path
    )


def test_provider_factory_selects_piper_model(tmp_path: Path) -> None:
    provider = create_tts_provider(
        TTSConfig(
            provider="piper",
            voice="en_US-lessac-medium",
            model_dir=tmp_path,
            length_scale=0.9,
            fallback_voice="en_US-lessac-medium",
        )
    )

    assert isinstance(provider, PiperProvider)
    assert provider.model_path == tmp_path / "en_US-lessac-medium.onnx"
    assert provider.length_scale == 0.9
    assert provider.fallback_model_path == tmp_path / "en_US-lessac-medium.onnx"
