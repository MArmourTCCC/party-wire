from __future__ import annotations

import hashlib
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from partywire.content import ContentItem, ContentLibrary
from partywire.services.jokes import (
    JokesService,
    JokeAPIClient,
    asterisk_playback_path,
    candidate_from_payload,
    format_joke,
    is_kid_safe,
    joke_content_hash,
    normalize_joke_text,
)


def _add_joke(
    library: ContentLibrary,
    text: str,
    *,
    setup: str | None = None,
    punchline: str | None = None,
) -> ContentItem:
    item, inserted = library.add(
        service="jokes",
        source="test",
        source_id=None,
        setup=setup,
        punchline=punchline,
        full_text=text,
        category="Pun",
        content_hash=hashlib.sha256(text.casefold().encode()).hexdigest(),
    )
    assert inserted
    return item


def _ready(library: ContentLibrary, audio_dir: Path, item: ContentItem) -> None:
    filename = f"{item.id:06d}.ulaw"
    audio_dir.mkdir(parents=True, exist_ok=True)
    (audio_dir / filename).write_bytes(b"audio")
    library.set_audio_filename("jokes", item.id, filename)


def test_normalization_and_hash_ignore_whitespace_and_smart_punctuation() -> None:
    first = normalize_joke_text("  Why   now?  \u201cBecause.\u201d ")
    second = normalize_joke_text('Why now? "Because."')

    assert first == second
    assert joke_content_hash(None, None, first) == joke_content_hash(None, None, second)


def test_library_deduplicates_same_content_from_different_source_ids(tmp_path: Path) -> None:
    library = ContentLibrary(tmp_path / "library.sqlite3")
    library.initialize()
    content_hash = joke_content_hash(None, None, "A clean joke.")

    _, first_inserted = library.add(
        service="jokes", source="api", source_id="1", setup=None, punchline=None,
        full_text="A clean joke.", category="Pun", content_hash=content_hash,
    )
    _, second_inserted = library.add(
        service="jokes", source="api", source_id="999", setup=None, punchline=None,
        full_text="A clean joke.", category="Misc", content_hash=content_hash,
    )

    assert first_inserted is True
    assert second_inserted is False
    assert library.stats("jokes").total == 1


@pytest.mark.parametrize(
    ("text", "category", "flags"),
    [
        ("A joke about beer", "Pun", {}),
        ("A harmless sentence", "Political", {}),
        ("A harmless sentence", "Pun", {"explicit": True}),
    ],
)
def test_local_safety_filter_rejects_prohibited_content(
    text: str, category: str, flags: dict[str, bool]
) -> None:
    assert is_kid_safe(text, category=category, flags=flags) is False


def test_candidate_parsing_and_setup_punchline_formatting() -> None:
    candidate = candidate_from_payload(
        {
            "id": 12,
            "type": "twopart",
            "setup": "Why did the bicycle fall over?",
            "delivery": "Because it was two tired.",
            "category": "Pun",
            "flags": {},
        }
    )
    assert candidate is not None
    item = ContentItem(
        id=1, service="jokes", source="test", source_id="12",
        setup=candidate.setup, punchline=candidate.punchline,
        full_text=candidate.full_text, category="Pun", enabled=True,
        audio_filename="000001.ulaw", content_hash=candidate.content_hash,
        created_at=0, updated_at=0, last_played_at=None, play_count=0,
    )
    assert format_joke(item) == (
        "Why did the bicycle fall over?\n\nBecause it was two tired."
    )


def test_jokeapi_request_uses_provider_safety_controls_without_live_http() -> None:
    payload = {
        "error": False,
        "amount": 1,
        "jokes": [
            {
                "id": 1,
                "type": "single",
                "joke": "A clean test joke.",
                "category": "Pun",
                "flags": {},
            }
        ],
    }

    class Response:
        headers: dict[str, str] = {}

        def raise_for_status(self) -> None:
            pass

        def iter_content(self, chunk_size: int):
            yield json.dumps(payload).encode()

        def close(self) -> None:
            pass

    class Session:
        def __init__(self) -> None:
            self.url = ""
            self.kwargs = {}

        def get(self, url: str, **kwargs):
            self.url = url
            self.kwargs = kwargs
            return Response()

    session = Session()

    records = JokeAPIClient(session).fetch_batch(amount=10)

    assert len(records) == 1
    assert session.url.startswith("https://")
    assert "safe-mode" in session.kwargs["params"]
    assert session.kwargs["params"]["blacklistFlags"] == (
        "nsfw,religious,political,racist,sexist,explicit"
    )
    assert session.kwargs["timeout"] == (3.05, 10)


def test_selection_avoids_recent_jokes_and_updates_metadata(tmp_path: Path) -> None:
    library = ContentLibrary(tmp_path / "library.sqlite3", clock=lambda: 100.0)
    library.initialize()
    audio_dir = tmp_path / "audio"
    items = [_add_joke(library, f"Joke {number}") for number in range(3)]
    for item in items:
        _ready(library, audio_dir, item)

    selected = [
        library.select(
            "jokes", recent_exclusion_count=2, audio_root=audio_dir,
            chooser=lambda choices: choices[0],
        )
        for _ in range(4)
    ]

    assert [item.id for item in selected if item] == [1, 2, 3, 1]
    first = library.list_items("jokes")[0]
    assert first.play_count == 2
    assert first.last_played_at == 100.0


def test_selection_prefers_lowest_play_count_and_handles_one_item(tmp_path: Path) -> None:
    library = ContentLibrary(tmp_path / "library.sqlite3")
    library.initialize()
    audio_dir = tmp_path / "audio"
    first = _add_joke(library, "First")
    second = _add_joke(library, "Second")
    _ready(library, audio_dir, first)
    _ready(library, audio_dir, second)

    one = library.select(
        "jokes", recent_exclusion_count=0, audio_root=audio_dir,
        chooser=lambda choices: choices[0],
    )
    two = library.select(
        "jokes", recent_exclusion_count=0, audio_root=audio_dir,
        chooser=lambda choices: choices[0],
    )
    assert one and two and (one.id, two.id) == (first.id, second.id)

    library.set_enabled("jokes", second.id, False)
    repeated = library.select(
        "jokes", recent_exclusion_count=10, audio_root=audio_dir,
        chooser=lambda choices: choices[0],
    )
    assert repeated and repeated.id == first.id


def test_disabled_and_missing_audio_items_are_never_selected(tmp_path: Path) -> None:
    library = ContentLibrary(tmp_path / "library.sqlite3")
    library.initialize()
    audio_dir = tmp_path / "audio"
    disabled = _add_joke(library, "Disabled")
    missing = _add_joke(library, "Missing audio")
    playable = _add_joke(library, "Playable")
    _ready(library, audio_dir, disabled)
    _ready(library, audio_dir, playable)
    library.set_enabled("jokes", disabled.id, False)
    library.set_audio_filename("jokes", missing.id, "000002.ulaw")

    selected = library.select("jokes", recent_exclusion_count=10, audio_root=audio_dir)

    assert selected and selected.id == playable.id


def test_concurrent_selections_keep_play_counts_consistent(tmp_path: Path) -> None:
    library = ContentLibrary(tmp_path / "library.sqlite3")
    library.initialize()
    audio_dir = tmp_path / "audio"
    items = [_add_joke(library, f"Concurrent joke {number}") for number in range(5)]
    for item in items:
        _ready(library, audio_dir, item)

    def select_one(_: int) -> int:
        selected = library.select(
            "jokes", recent_exclusion_count=2, audio_root=audio_dir
        )
        assert selected is not None
        return selected.id

    with ThreadPoolExecutor(max_workers=5) as executor:
        selected_ids = list(executor.map(select_one, range(20)))

    assert len(selected_ids) == 20
    assert sum(item.play_count for item in library.list_items("jokes")) == 20


class FailingProvider:
    def fetch_batch(self, *, amount: int = 10):
        raise TimeoutError("offline")


class FailingPublisher:
    def publish(self, text: str, destination: Path) -> Path:
        raise RuntimeError("TTS failed")


class BatchProvider:
    def __init__(self) -> None:
        self.next_id = 0
        self.calls = 0

    def fetch_batch(self, *, amount: int = 10):
        self.calls += 1
        records = []
        for _ in range(amount):
            joke_id = self.next_id
            self.next_id += 1
            records.append(
                {
                    "id": joke_id,
                    "type": "single",
                    "joke": f"Why was number {joke_id} happy? It found its place.",
                    "category": "Pun",
                    "flags": {
                        "nsfw": False,
                        "religious": False,
                        "political": False,
                        "racist": False,
                        "sexist": False,
                        "explicit": False,
                    },
                }
            )
        return records


class WritingPublisher:
    def publish(self, text: str, destination: Path) -> Path:
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(b"ulaw")
        return destination

    def publish_segments(
        self, texts: list[str], destination: Path, *, pause_seconds: float
    ) -> Path:
        return self.publish(" ".join(texts), destination)


def test_initial_refresh_populates_configured_minimum_and_generates_audio(
    app_config, tmp_path: Path
) -> None:
    library = ContentLibrary(tmp_path / "library.sqlite3")
    provider = BatchProvider()
    service = JokesService(
        app_config, WritingPublisher(), logging.getLogger("test.jokes"),
        provider=provider, library=library,
    )

    result = service.refresh()

    assert result.success is True
    assert result.accepted == 50
    assert result.generated == 50
    assert provider.calls == 5
    assert library.stats("jokes").audio_ready == 50
    assert len(list((app_config.system.audio_dir / "jokes").glob("*.ulaw"))) == 50

    def publish_segments(self, texts: list[str], destination: Path, *, pause_seconds: float):
        raise RuntimeError("TTS failed")


def test_api_failure_preserves_existing_library_and_audio(app_config, tmp_path: Path) -> None:
    library = ContentLibrary(tmp_path / "library.sqlite3")
    library.initialize()
    item = _add_joke(library, "Already local")
    audio_dir = app_config.system.audio_dir / "jokes"
    _ready(library, audio_dir, item)
    audio_path = audio_dir / "000001.ulaw"

    service = JokesService(
        app_config, FailingPublisher(), logging.getLogger("test.jokes"),
        provider=FailingProvider(), library=library,
    )
    result = service.refresh()

    assert result.success is False
    assert library.stats("jokes").total == 1
    assert audio_path.read_bytes() == b"audio"


def test_audio_failure_preserves_known_good_destination(app_config, tmp_path: Path) -> None:
    library = ContentLibrary(tmp_path / "library.sqlite3")
    library.initialize()
    item = _add_joke(library, "Needs metadata")
    audio_path = app_config.system.audio_dir / "jokes" / f"{item.id:06d}.ulaw"
    audio_path.parent.mkdir(parents=True)
    audio_path.write_bytes(b"known-good")
    service = JokesService(
        app_config, FailingPublisher(), logging.getLogger("test.jokes"),
        provider=FailingProvider(), library=library,
    )

    result = service.maintain()

    assert result.success is False
    assert audio_path.read_bytes() == b"known-good"


def test_asterisk_playback_path_is_extensionless_and_validated() -> None:
    item = ContentItem(
        id=23, service="jokes", source="test", source_id=None, setup=None,
        punchline=None, full_text="Joke", category="Pun", enabled=True,
        audio_filename="000023.ulaw", content_hash="hash", created_at=0,
        updated_at=0, last_played_at=None, play_count=0,
    )
    assert asterisk_playback_path(item) == "partywire/jokes/000023"

    unsafe = ContentItem(**{**item.__dict__, "audio_filename": "../weather.ulaw"})
    with pytest.raises(ValueError, match="unsafe"):
        asterisk_playback_path(unsafe)
