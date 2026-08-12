from __future__ import annotations

import logging
from pathlib import Path

import pytest

from partywire.audio import AudioError, AudioPublisher, atomic_publish


def test_atomic_publish_replaces_complete_audio(tmp_path: Path) -> None:
    destination = tmp_path / "weather.ulaw"
    destination.write_bytes(b"known-good")
    source = tmp_path / ".weather.new"
    source.write_bytes(b"complete-new-audio")

    atomic_publish(source, destination)

    assert destination.read_bytes() == b"complete-new-audio"
    assert not source.exists()


def test_atomic_publish_rejects_empty_file_and_preserves_destination(tmp_path: Path) -> None:
    destination = tmp_path / "weather.ulaw"
    destination.write_bytes(b"known-good")
    source = tmp_path / ".weather.empty"
    source.write_bytes(b"")

    with pytest.raises(AudioError, match="empty or missing"):
        atomic_publish(source, destination)

    assert destination.read_bytes() == b"known-good"


class FakeTTS:
    def synthesize(self, text: str, output_path: Path) -> Path:
        output_path.write_bytes(b"wav-data")
        return output_path


class FailingConverter:
    def convert(self, input_path: Path, output_path: Path) -> None:
        output_path.write_bytes(b"partial")
        raise AudioError("simulated conversion failure")


def test_conversion_failure_preserves_known_good_audio(tmp_path: Path) -> None:
    destination = tmp_path / "weather.ulaw"
    destination.write_bytes(b"known-good")
    publisher = AudioPublisher(FakeTTS(), FailingConverter(), logging.getLogger("test.audio"))

    with pytest.raises(AudioError, match="simulated conversion failure"):
        publisher.publish("Weather text", destination)

    assert destination.read_bytes() == b"known-good"
