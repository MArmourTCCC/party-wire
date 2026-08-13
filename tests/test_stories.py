from __future__ import annotations

import logging
from pathlib import Path

import pytest

from partywire.config import ConfigurationError
from partywire.content import ContentLibrary
from partywire.services.stories import (
    StoriesService,
    StoryCandidate,
    StorageLimitError,
    asterisk_story_paths,
    candidates_from_librivox_book,
    normalize_story_text,
    story_content_hash,
    valid_story_audio,
)


def _candidate(
    source_id: str = "7",
    *,
    title: str = "The Tale of Test Rabbit",
    author: str | None = "Example Author",
    duration: int = 420,
    language: str = "English",
) -> StoryCandidate:
    return StoryCandidate(
        source_id=source_id,
        title=title,
        author=author,
        narrator="Example Reader",
        collection="Children's Short Works",
        category="children",
        duration_seconds=duration,
        language=language,
        source_page_url="https://librivox.org/example/",
        audio_source_url=f"https://archive.org/download/example/{source_id}.mp3",
        content_hash=story_content_hash(title, author),
    )


def _service(app_config, **kwargs) -> StoriesService:
    app_config.services["stories"] = {
        "enabled": True,
        "provider": "librivox",
        "collection_ids": [17979],
        "minimum_duration_seconds": 180,
        "maximum_duration_seconds": 1200,
        "recent_exclusion_count": 20,
        "import_limit": 25,
        "maximum_library_items": 250,
        "maximum_source_file_mb": 32,
        "maximum_storage_mb": 4096,
        "minimum_free_space_mb": 128,
        "keep_source_audio": False,
        "title_blacklist": [],
        "author_blacklist": [],
    }
    publisher = kwargs.pop("publisher", None)
    return StoriesService(
        app_config, publisher, logging.getLogger("test"), **kwargs
    )


def test_librivox_structured_metadata_parsing_and_normalization() -> None:
    record = {
        "id": "50",
        "title": "  Children's   Short Works  ",
        "language": "English",
        "url_librivox": "https://librivox.org/children/",
        "authors": [{"first_name": "Beatrix", "last_name": "Potter"}],
        "sections": [
            {
                "id": "101",
                "title": "  Peter\nRabbit ",
                "listen_url": "https://archive.org/peter.mp3",
                "language": "English",
                "playtime": "463",
                "readers": [{"display_name": "Jane Reader"}],
            },
            {"id": "102", "title": "Bad URL", "listen_url": "http://bad", "playtime": "400"},
        ],
    }

    candidates = candidates_from_librivox_book(record)

    assert len(candidates) == 1
    candidate = candidates[0]
    assert candidate.title == "Peter Rabbit"
    assert candidate.author == "Beatrix Potter"
    assert candidate.narrator == "Jane Reader"
    assert candidate.duration_seconds == 463
    assert normalize_story_text("  one\n two ") == "one two"


def test_story_hash_deduplicates_formatting_but_distinguishes_authors() -> None:
    title = normalize_story_text(" The  Tale ")
    assert story_content_hash(title, "An Author") == story_content_hash("The Tale", "An Author")
    assert story_content_hash(title, "An Author") != story_content_hash(title, "Another Author")


@pytest.mark.parametrize(
    "candidate",
    [
        _candidate(duration=179),
        _candidate(duration=1201),
        _candidate(language="French"),
    ],
)
def test_duration_and_language_filters(app_config, candidate: StoryCandidate) -> None:
    assert _service(app_config)._accepted(candidate) is False


def test_blacklist_is_metadata_control_not_a_profanity_claim(app_config) -> None:
    service = _service(app_config)
    service.settings["title_blacklist"] = ["test rabbit"]
    assert service._accepted(_candidate()) is False


def test_library_schema_preserves_long_form_metadata_and_enable_controls(app_config) -> None:
    service = _service(app_config)
    service.library.initialize()
    candidate = _candidate()
    item, inserted = service.library.add(
        service="stories", source="librivox", source_id=candidate.source_id,
        setup=None, punchline=None, full_text=candidate.title, category=candidate.category,
        content_hash=candidate.content_hash, author=candidate.author,
        narrator=candidate.narrator, collection=candidate.collection,
        duration_seconds=candidate.duration_seconds, language=candidate.language,
        source_page_url=candidate.source_page_url,
        audio_source_url=candidate.audio_source_url,
    )
    assert inserted and item.author == "Example Author" and item.duration_seconds == 420
    assert service.library.set_enabled("stories", item.id, False)
    assert service.library.get_item("stories", item.id).enabled is False


def test_asterisk_paths_are_local_and_validate_filenames(app_config) -> None:
    service = _service(app_config)
    service.library.initialize()
    candidate = _candidate()
    item, _ = service.library.add(
        service="stories", source="librivox", source_id="7", setup=None,
        punchline=None, full_text=candidate.title, category="children",
        content_hash=candidate.content_hash,
    )
    service.library.set_story_media(
        "stories", item.id, audio_filename="000001.ulaw",
        intro_filename="intros/000001.ulaw", source_filename=None, audio_hash="hash",
    )
    ready = service.library.get_item("stories", item.id)
    assert ready is not None
    assert asterisk_story_paths(ready) == (
        "partywire/stories/intros/000001",
        "partywire/stories/000001",
    )


def test_story_audio_validation_rejects_truncated_successful_conversion(
    tmp_path: Path,
) -> None:
    library = ContentLibrary(tmp_path / "library.sqlite3")
    library.initialize()
    item, _ = library.add(
        service="stories", source="test", source_id="1", setup=None,
        punchline=None, full_text="A story", category="children",
        content_hash="hash", duration_seconds=60,
    )
    audio = tmp_path / "000001.ulaw"
    audio.write_bytes(b"x" * 480)
    assert valid_story_audio(item, audio) is False

    audio.write_bytes(b"x" * (60 * 8_000))
    assert valid_story_audio(item, audio) is True


def test_storage_limit_and_free_space_reserve_are_both_enforced(app_config, monkeypatch) -> None:
    service = _service(app_config)
    service.settings["maximum_storage_mb"] = 128
    monkeypatch.setattr(service, "storage_stats", lambda: type("Stats", (), {
        "library_bytes": 127 * 1024 * 1024,
        "limit_bytes": 128 * 1024 * 1024,
        "disk_free_bytes": 10 * 1024 * 1024 * 1024,
        "minimum_free_bytes": 128 * 1024 * 1024,
    })())
    with pytest.raises(StorageLimitError, match="library limit"):
        service._check_storage(source_bytes=1_000_000, duration_seconds=600)

    monkeypatch.setattr(service, "storage_stats", lambda: type("Stats", (), {
        "library_bytes": 0,
        "limit_bytes": 128 * 1024 * 1024,
        "disk_free_bytes": 129 * 1024 * 1024,
        "minimum_free_bytes": 128 * 1024 * 1024,
    })())
    with pytest.raises(StorageLimitError, match="free disk"):
        service._check_storage(source_bytes=1_000_000, duration_seconds=60)


def test_intro_formatting_degrades_without_author() -> None:
    assert StoriesService.intro_text(_candidate()).endswith(", by Example Author.")
    assert StoriesService.intro_text(_candidate(author=None)) == (
        "Today's story is The Tale of Test Rabbit."
    )


def test_shared_outro_is_generated_once_and_regenerated_for_profile_change(
    app_config,
) -> None:
    class PromptPublisher:
        def __init__(self) -> None:
            self.outros: list[dict[str, object]] = []

        def publish(self, text: str, destination: Path) -> Path:
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(b"unavailable")
            return destination

        def publish_sequence(self, texts, destination, **kwargs) -> Path:
            self.outros.append({"texts": texts, **kwargs})
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(b"outro")
            return destination

    publisher = PromptPublisher()
    service = _service(app_config, publisher=publisher)

    service.ensure_runtime()
    service.ensure_runtime()

    assert service.outro_path.read_bytes() == b"outro"
    assert publisher.outros == [
        {
            "texts": ["Thanks for calling Party Wire. Goodbye."],
            "pauses_seconds": [],
            "leading_silence_seconds": 0.8,
            "trailing_silence_seconds": 0.6,
        }
    ]

    service.settings["outro_text"] = "Good night from Party Wire."
    service.ensure_runtime()
    assert len(publisher.outros) == 2


@pytest.mark.parametrize(
    ("key", "value", "message"),
    [
        ("outro_text", 7, "outro_text must be text"),
        ("outro_pause_seconds", -1, "between 0 and 10"),
        ("closing_pause_seconds", 11, "between 0 and 10"),
    ],
)
def test_outro_configuration_is_validated(app_config, key, value, message) -> None:
    service = _service(app_config)
    service.settings[key] = value
    with pytest.raises(ConfigurationError, match=message):
        service._validate_settings()


def test_refresh_failure_preserves_existing_playable_library(app_config) -> None:
    class OfflineProvider:
        def discover(self, settings):
            raise TimeoutError("offline")

    service = _service(app_config, provider=OfflineProvider())
    service.library.initialize()
    candidate = _candidate()
    item, _ = service.library.add(
        service="stories", source="librivox", source_id="7", setup=None,
        punchline=None, full_text=candidate.title, category="children",
        content_hash=candidate.content_hash,
    )
    service.audio_dir.mkdir(parents=True)
    (service.audio_dir / "000001.ulaw").write_bytes(b"known-good")
    service.library.set_audio_filename("stories", item.id, "000001.ulaw")

    result = service.refresh()

    assert result.success is False
    assert (service.audio_dir / "000001.ulaw").read_bytes() == b"known-good"
    assert service.library.get_item("stories", item.id).enabled is True


class _DownloadResponse:
    headers = {"Content-Length": "2048"}

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.closed = False

    def raise_for_status(self) -> None:
        pass

    def iter_content(self, chunk_size: int):
        yield b"x" * 1024
        if self.fail:
            raise OSError("connection lost")
        yield b"y" * 1024

    def close(self) -> None:
        self.closed = True


class _DownloadSession:
    def __init__(self, response: _DownloadResponse) -> None:
        self.response = response

    def get(self, *args, **kwargs):
        return self.response


def test_incomplete_download_is_removed(app_config, tmp_path: Path) -> None:
    response = _DownloadResponse(fail=True)
    service = _service(app_config, session=_DownloadSession(response))
    destination = tmp_path / "partial.mp3"

    with pytest.raises(OSError, match="connection lost"):
        service._download(_candidate(), destination)

    assert not destination.exists()
    assert response.closed is True


def test_conversion_failure_preserves_previous_valid_story(app_config) -> None:
    class FailingConverter:
        def convert_long_form(self, input_path: Path, output_path: Path) -> None:
            raise RuntimeError("conversion failed")

    service = _service(
        app_config,
        session=_DownloadSession(_DownloadResponse()),
        converter=FailingConverter(),
    )
    service.library.initialize()
    candidate = _candidate()
    item, _ = service.library.add(
        service="stories", source="librivox", source_id="7", setup=None,
        punchline=None, full_text=candidate.title, category="children",
        content_hash=candidate.content_hash,
    )
    service.audio_dir.mkdir(parents=True)
    previous = service.audio_dir / "000001.ulaw"
    previous.write_bytes(b"previous-known-good")

    with pytest.raises(RuntimeError, match="conversion failed"):
        service._import(item, candidate)

    assert previous.read_bytes() == b"previous-known-good"
    assert list(service.source_dir.glob(".import-*")) == []


def test_truncated_conversion_is_rejected_before_publication(app_config) -> None:
    class TruncatingConverter:
        def convert_long_form(self, input_path: Path, output_path: Path) -> None:
            output_path.write_bytes(b"far-too-short")

    service = _service(
        app_config,
        session=_DownloadSession(_DownloadResponse()),
        converter=TruncatingConverter(),
    )
    service.library.initialize()
    candidate = _candidate()
    item, _ = service.library.add(
        service="stories", source="librivox", source_id="7", setup=None,
        punchline=None, full_text=candidate.title, category="children",
        content_hash=candidate.content_hash, duration_seconds=candidate.duration_seconds,
    )
    service.audio_dir.mkdir(parents=True)
    previous = service.audio_dir / "000001.ulaw"
    previous.write_bytes(b"previous")

    with pytest.raises(RuntimeError, match="duration mismatch"):
        service._import(item, candidate)

    assert previous.read_bytes() == b"previous"


def test_refresh_repairs_truncated_duplicate_instead_of_skipping(
    app_config, monkeypatch
) -> None:
    candidate = _candidate()

    class OneProvider:
        def discover(self, settings):
            return [candidate]

    service = _service(app_config, provider=OneProvider())
    service.library.initialize()
    item, _ = service.library.add(
        service="stories", source="librivox", source_id="7", setup=None,
        punchline=None, full_text=candidate.title, category="children",
        content_hash=candidate.content_hash, duration_seconds=candidate.duration_seconds,
    )
    service.audio_dir.mkdir(parents=True)
    broken = service.audio_dir / "000001.ulaw"
    broken.write_bytes(b"truncated")
    service.library.set_audio_filename("stories", item.id, "000001.ulaw")

    def repair(existing_item, existing_candidate):
        assert existing_item.id == item.id
        broken.write_bytes(b"x" * (candidate.duration_seconds * 8_000))

    monkeypatch.setattr(service, "_import", repair)

    result = service.refresh()

    assert result.success is True
    assert result.duplicates == 1
    assert result.imported == 1
    assert valid_story_audio(service.library.get_item("stories", item.id), broken)


def test_invalid_configuration_rejects_unbounded_shapes(app_config) -> None:
    app_config.services["stories"] = {
        "enabled": True,
        "provider": "librivox",
        "collection_ids": "everything",
    }
    with pytest.raises(ConfigurationError, match="collection_ids"):
        StoriesService(app_config, None, logging.getLogger("test"))
