from __future__ import annotations

import logging
import wave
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
    def __init__(self) -> None:
        self.calls: list[str] = []

    def synthesize(self, text: str, output_path: Path) -> Path:
        self.calls.append(text)
        with wave.open(str(output_path), "wb") as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(22050)
            audio.writeframes(b"\x00\x00" * 20)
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


class SegmentConverter:
    def concatenate(
        self,
        input_paths: list[Path],
        output_path: Path,
        *,
        pauses_seconds: list[float],
        leading_silence_seconds: float,
        trailing_silence_seconds: float,
    ) -> None:
        assert len(input_paths) == 2
        assert pauses_seconds == [1.25]
        assert leading_silence_seconds == 0
        assert trailing_silence_seconds == 0
        output_path.write_bytes(b"joined-wav")

    def convert(self, input_path: Path, output_path: Path) -> None:
        assert input_path.read_bytes() == b"joined-wav"
        output_path.write_bytes(b"ulaw-audio")


def test_segment_publication_reuses_audio_pipeline_and_publishes_atomically(
    tmp_path: Path,
) -> None:
    destination = tmp_path / "jokes" / "000001.ulaw"
    publisher = AudioPublisher(FakeTTS(), SegmentConverter(), logging.getLogger("test.audio"))

    publisher.publish_segments(
        ["Why did it cross?", "To reach the other side."],
        destination,
        pause_seconds=1.25,
    )

    assert destination.read_bytes() == b"ulaw-audio"


def test_sequence_publication_supports_opening_variable_pauses_and_closing_tail(
    tmp_path: Path,
) -> None:
    destination = tmp_path / "jokes" / "000002.ulaw"

    class SequenceConverter(SegmentConverter):
        def concatenate(
            self,
            input_paths: list[Path],
            output_path: Path,
            *,
            pauses_seconds: list[float],
            leading_silence_seconds: float,
            trailing_silence_seconds: float,
        ) -> None:
            assert len(input_paths) == 4
            assert pauses_seconds == [0.7, 1.8, 0.9]
            assert leading_silence_seconds == 0.4
            assert trailing_silence_seconds == 0.6
            output_path.write_bytes(b"joined-wav")

    publisher = AudioPublisher(
        FakeTTS(), SequenceConverter(), logging.getLogger("test.audio")
    )

    publisher.publish_sequence(
        ["Here's your joke.", "Setup?", "Punchline.", "Thanks for calling."],
        destination,
        pauses_seconds=[0.7, 1.8, 0.9],
        leading_silence_seconds=0.4,
        trailing_silence_seconds=0.6,
    )

    assert destination.read_bytes() == b"ulaw-audio"


def test_prepared_speech_is_synthesized_once_and_reused(tmp_path: Path) -> None:
    tts = FakeTTS()
    publisher = AudioPublisher(tts, SegmentConverter(), logging.getLogger("test.audio"))
    cache_path = tmp_path / "cache" / "intro.wav"

    first = publisher.prepare_speech("Here's your joke.", cache_path)
    second = publisher.prepare_speech("Here's your joke.", cache_path)

    assert first == second == cache_path
    assert tts.calls == ["Here's your joke."]
    assert cache_path.read_bytes().startswith(b"RIFF")


def test_sequence_reuses_prepared_segments_without_synthesizing_them(
    tmp_path: Path,
) -> None:
    destination = tmp_path / "jokes" / "000003.ulaw"
    intro = tmp_path / "cache" / "intro.wav"
    outro = tmp_path / "cache" / "outro.wav"
    intro.parent.mkdir(parents=True)
    FakeTTS().synthesize("intro", intro)
    FakeTTS().synthesize("outro", outro)
    tts = FakeTTS()

    class PreparedConverter(SegmentConverter):
        def concatenate(
            self,
            input_paths: list[Path],
            output_path: Path,
            *,
            pauses_seconds: list[float],
            leading_silence_seconds: float,
            trailing_silence_seconds: float,
        ) -> None:
            assert input_paths[0] == intro
            assert input_paths[2] == outro
            output_path.write_bytes(b"joined-wav")

    publisher = AudioPublisher(
        tts, PreparedConverter(), logging.getLogger("test.audio")
    )
    publisher.publish_sequence(
        ["Here's your joke.", "A local joke.", "Thanks for calling."],
        destination,
        pauses_seconds=[0.7, 0.8],
        prepared_segments={0: intro, 2: outro},
    )

    assert tts.calls == ["A local joke."]
    assert destination.read_bytes() == b"ulaw-audio"
