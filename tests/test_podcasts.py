from __future__ import annotations

import hashlib
import logging
from pathlib import Path

import pytest

from partywire.config import ConfigurationError
from partywire.audio import AudioError
from partywire.runner import print_podcast_status
from partywire.services.podcasts import (
    DownloadedMedia,
    FFmpegTranscoder,
    PodcastCandidate,
    PodcastDownloader,
    PodcastFeedClient,
    PodcastLibrary,
    PodcastsService,
    asterisk_paths,
    intro_text,
    menu_text,
    parse_podcast_feed,
    podcast_settings,
)


FIXTURE = Path("tests/fixtures/podcast_feed.xml").read_bytes()


def candidate(number: int, *, published_at: float | None = None) -> PodcastCandidate:
    source_key = f"guid-{number}"
    return PodcastCandidate(
        id=hashlib.sha256(f"wow-in-the-world\0{source_key}".encode()).hexdigest()[:20],
        show_id="wow-in-the-world",
        source_guid=source_key,
        source_key=source_key,
        title=f"Episode {number}",
        published_at=published_at if published_at is not None else float(number),
        description=f"Description {number}",
        source_url=f"https://example.test/episode/{number}",
        media_url=f"https://cdn.example.test/{number}.mp3",
        media_mime_type="audio/mpeg",
        duration_seconds=1200,
        explicit="false",
        image_url=None,
    )


def ready(library: PodcastLibrary, audio_root: Path, item: PodcastCandidate) -> None:
    episode = library.upsert(item)
    intro_filename = f"intros/{episode.id}.ulaw"
    audio_filename = f"{episode.id}.ulaw"
    (audio_root / "intros").mkdir(parents=True, exist_ok=True)
    (audio_root / intro_filename).write_bytes(b"intro")
    (audio_root / audio_filename).write_bytes(b"audio")
    library.mark_ready(
        episode.show_id,
        episode.id,
        source_filename=None,
        asterisk_filename=audio_filename,
        intro_filename=intro_filename,
        content_hash="source-hash",
        intro_hash="intro-hash",
    )


def test_rss_parsing_extracts_enclosure_guid_and_podcast_metadata() -> None:
    show_title, episodes = parse_podcast_feed(FIXTURE, "wow-in-the-world")

    assert show_title == "Wow in the World"
    assert len(episodes) == 3
    first = episodes[0]
    assert first.source_guid == "wow-guid-003"
    assert first.title == "The Science of Super Smell"
    assert first.description == "Science, jokes, and big discoveries."
    assert first.media_url == "https://cdn.example.test/super-smell.mp3"
    assert first.media_mime_type == "audio/mpeg"
    assert first.duration_seconds == 1425
    assert first.explicit == "false"
    assert first.image_url == "https://example.test/smell.jpg"


def test_rss_guid_fallback_is_stable_and_never_uses_title_alone() -> None:
    _, first = parse_podcast_feed(FIXTURE, "wow-in-the-world")
    _, second = parse_podcast_feed(FIXTURE, "wow-in-the-world")
    guidless = next(item for item in first if item.source_guid is None)
    repeated = next(item for item in second if item.source_guid is None)

    assert guidless.source_key == guidless.media_url
    assert guidless.id == repeated.id
    assert guidless.id != hashlib.sha256(guidless.title.encode()).hexdigest()[:20]


def test_duplicate_guid_is_imported_only_once() -> None:
    duplicate_feed = b"""<rss version="2.0"><channel><title>Show</title>
      <item><guid>same</guid><title>First copy</title>
        <enclosure url="https://example.test/one.mp3" type="audio/mpeg"/></item>
      <item><guid>same</guid><title>Second copy</title>
        <enclosure url="https://example.test/two.mp3" type="audio/mpeg"/></item>
      </channel></rss>"""

    _, episodes = parse_podcast_feed(duplicate_feed, "wow-in-the-world")

    assert len(episodes) == 1
    assert episodes[0].source_guid == "same"


def test_malformed_items_are_skipped_and_title_filters_are_generic(app_config) -> None:
    _, episodes = parse_podcast_feed(FIXTURE, "wow-in-the-world")
    _, shows = podcast_settings(app_config)
    show = shows["wow-in-the-world"]

    assert [episode.title for episode in episodes if show.accepts(episode.title)] == [
        "The Science of Super Smell",
        "GUID-less but valid",
    ]


def test_feed_client_enforces_streaming_https_and_bounded_request_controls() -> None:
    class Response:
        url = "https://rss.example.test/show"
        headers = {
            "Content-Type": "application/rss+xml; charset=utf-8",
            "Content-Length": str(len(FIXTURE)),
        }

        def raise_for_status(self) -> None:
            pass

        def iter_content(self, chunk_size: int):
            yield FIXTURE

        def close(self) -> None:
            pass

    class Session:
        max_redirects = 0

        def __init__(self) -> None:
            self.kwargs = {}

        def get(self, url: str, **kwargs):
            self.kwargs = kwargs
            return Response()

    session = Session()

    assert PodcastFeedClient(session).fetch("https://rss.example.test/show") == FIXTURE
    assert session.max_redirects == 5
    assert session.kwargs["stream"] is True
    assert session.kwargs["allow_redirects"] is True
    assert session.kwargs["timeout"] == (5.0, 30.0)


def test_multi_show_configuration_is_parsed_without_code_changes(app_config) -> None:
    app_config.services["podcasts"]["shows"]["brains-on"] = {
        "enabled": True,
        "name": "Brains On!",
        "menu_digit": 2,
        "direct_extension": 615,
        "feed_url": "https://example.test/brains-on.xml",
        "cache_episode_count": 4,
        "keep_source_audio": True,
        "include_title_patterns": ["Science"],
        "exclude_title_patterns": [],
    }

    _, shows = podcast_settings(app_config)

    assert set(shows) == {"wow-in-the-world", "brains-on"}
    assert shows["brains-on"].cache_episode_count == 4
    assert shows["brains-on"].keep_source_audio is True
    assert menu_text(list(shows.values())) == (
        "Welcome to the Kids Podcast Line. For Wow in the World, dial 1. "
        "For Brains On!, dial 2."
    )


@pytest.mark.parametrize(
    "field,value,match",
    [
        ("menu_digit", 1, "unique menu_digit"),
        ("direct_extension", 614, "unique direct_extension"),
    ],
)
def test_multi_show_configuration_rejects_duplicate_routes(
    app_config, field: str, value: int, match: str
) -> None:
    app_config.services["podcasts"]["shows"]["brains-on"] = {
        "enabled": True,
        "name": "Brains On!",
        "menu_digit": 2,
        "direct_extension": 615,
        "feed_url": "https://example.test/brains-on.xml",
        "cache_episode_count": 4,
    }
    app_config.services["podcasts"]["shows"]["brains-on"][field] = value

    with pytest.raises(ConfigurationError, match=match):
        podcast_settings(app_config)


def test_random_multi_show_mode_does_not_require_dial_routes(app_config) -> None:
    app_config.services["podcasts"]["multi_show_mode"] = "random"
    app_config.services["podcasts"]["shows"]["brains-on"] = {
        "enabled": True,
        "name": "Brains On!",
        "feed_url": "https://example.test/brains-on.xml",
        "cache_episode_count": 4,
    }
    app_config.services["podcasts"]["shows"]["wow-in-the-world"].pop("menu_digit")
    app_config.services["podcasts"]["shows"]["wow-in-the-world"].pop(
        "direct_extension"
    )

    settings, shows = podcast_settings(app_config)

    assert settings["multi_show_mode"] == "random"
    assert set(shows) == {"wow-in-the-world", "brains-on"}


def test_configuration_rejects_unknown_multi_show_mode(app_config) -> None:
    app_config.services["podcasts"]["multi_show_mode"] = "shuffle"

    with pytest.raises(ConfigurationError, match="multi_show_mode"):
        podcast_settings(app_config)


def test_configuration_rejects_non_https_feeds(app_config) -> None:
    app_config.services["podcasts"]["shows"]["wow-in-the-world"]["feed_url"] = (
        "http://example.test/feed"
    )

    with pytest.raises(ConfigurationError, match="HTTPS"):
        podcast_settings(app_config)


def test_recent_exclusion_low_play_preference_tiny_cache_and_disabled_items(
    tmp_path: Path,
) -> None:
    library = PodcastLibrary(tmp_path / "library.sqlite3", clock=lambda: 100.0)
    library.initialize()
    audio_root = tmp_path / "audio"
    entries = [candidate(number) for number in range(1, 4)]
    for item in entries:
        ready(library, audio_root, item)

    selected = [
        library.select(
            "wow-in-the-world",
            recent_exclusion_count=2,
            audio_root=audio_root,
            chooser=lambda choices: sorted(choices, key=lambda item: item.id)[0],
        )
        for _ in range(3)
    ]
    assert len({item.id for item in selected if item}) == 3
    assert sum(item.play_count for item in library.list("wow-in-the-world")) == 3

    for item in entries[1:]:
        library.set_enabled("wow-in-the-world", item.id, False)
    repeated = library.select(
        "wow-in-the-world", recent_exclusion_count=20, audio_root=audio_root
    )
    assert repeated and repeated.id == entries[0].id


def test_missing_audio_and_disabled_episodes_are_not_playable(tmp_path: Path) -> None:
    library = PodcastLibrary(tmp_path / "library.sqlite3")
    library.initialize()
    audio_root = tmp_path / "audio"
    first, second = candidate(1), candidate(2)
    ready(library, audio_root, first)
    ready(library, audio_root, second)
    library.set_enabled("wow-in-the-world", first.id, False)
    (audio_root / f"{second.id}.ulaw").unlink()

    assert library.select(
        "wow-in-the-world", recent_exclusion_count=2, audio_root=audio_root
    ) is None


def test_cache_eviction_prefers_oldest_and_ignores_processing(tmp_path: Path) -> None:
    library = PodcastLibrary(tmp_path / "library.sqlite3")
    library.initialize()
    audio_root = tmp_path / "audio"
    entries = [candidate(number) for number in range(1, 5)]
    for item in entries:
        ready(library, audio_root, item)
    library.set_processing("wow-in-the-world", entries[0].id, True)

    evicted = library.eviction_candidates("wow-in-the-world", 2)

    assert [item.id for item in evicted] == [entries[1].id]
    assert entries[0].id not in {item.id for item in evicted}


def test_service_cache_enforcement_removes_old_metadata_intro_audio_and_source(
    app_config, tmp_path: Path
) -> None:
    app_config.services["podcasts"]["shows"]["wow-in-the-world"]["cache_episode_count"] = 2
    library = PodcastLibrary(tmp_path / "library.sqlite3")
    library.initialize()
    podcasts = service(app_config, tmp_path, library=library)
    audio_root = app_config.system.audio_dir / "podcasts" / "wow-in-the-world"
    source_root = app_config.system.media_dir / "podcasts" / "wow-in-the-world" / "source"
    source_root.mkdir(parents=True)
    entries = [candidate(number) for number in range(1, 4)]
    for item in entries:
        ready(library, audio_root, item)
    oldest = library.get("wow-in-the-world", entries[0].id)
    assert oldest is not None
    source_file = source_root / f"{oldest.id}.mp3"
    source_file.write_bytes(b"source")
    with library._connect() as connection:
        connection.execute(
            "UPDATE podcast_episodes SET local_source_filename = ? WHERE id = ?",
            (source_file.name, oldest.id),
        )

    assert podcasts._evict(podcasts.shows["wow-in-the-world"]) == 1

    archived = library.get("wow-in-the-world", oldest.id)
    assert archived is not None
    assert archived.asterisk_filename is None
    assert archived.intro_filename is None
    assert archived.local_source_filename is None
    assert not (audio_root / f"{oldest.id}.ulaw").exists()
    assert not (audio_root / "intros" / f"{oldest.id}.ulaw").exists()
    assert not source_file.exists()


def test_generated_paths_and_intro_formatting_are_safe() -> None:
    assert intro_text(
        "Wow in the World", "A " + "very " * 80 + "long title"
    ).startswith("You're listening to Wow in the World. Today's episode is: A very")
    assert len(intro_text("Show", "word " * 100)) < 230


def test_podcast_transcoder_reuses_shared_long_form_pipeline(tmp_path: Path) -> None:
    class Converter:
        def __init__(self) -> None:
            self.call: tuple[Path, Path, str] | None = None

        def convert_long_form(
            self, source: Path, destination: Path, *, ffmpeg_executable: str
        ) -> None:
            self.call = (source, destination, ffmpeg_executable)
            destination.write_bytes(b"u" * 8_000)

    source = tmp_path / "episode.mp3"
    destination = tmp_path / "episode.ulaw"
    source.write_bytes(b"source")
    converter = Converter()

    FFmpegTranscoder(converter, ffmpeg_executable="ffmpeg-test").transcode(
        source, destination
    )

    assert converter.call == (source, destination, "ffmpeg-test")


def test_asterisk_paths_are_extensionless(tmp_path: Path) -> None:
    library = PodcastLibrary(tmp_path / "library.sqlite3")
    library.initialize()
    item = candidate(1)
    ready(library, tmp_path / "audio", item)
    episode = library.get("wow-in-the-world", item.id)
    assert episode is not None

    assert asterisk_paths("wow-in-the-world", episode) == (
        f"partywire/podcasts/wow-in-the-world/intros/{item.id}",
        f"partywire/podcasts/wow-in-the-world/{item.id}",
    )


class FeedClient:
    def __init__(self, data: bytes = FIXTURE, error: Exception | None = None) -> None:
        self.data = data
        self.error = error
        self.calls = 0

    def fetch(self, url: str) -> bytes:
        self.calls += 1
        if self.error:
            raise self.error
        return self.data


class Downloader:
    def __init__(self, payload: bytes = b"compressed-podcast") -> None:
        self.payload = payload
        self.calls = 0

    def download(self, url: str, directory: Path, *, max_bytes: int) -> DownloadedMedia:
        self.calls += 1
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f".fake-{self.calls}.mp3"
        path.write_bytes(self.payload)
        return DownloadedMedia(path, hashlib.sha256(self.payload).hexdigest(), "audio/mpeg")


class Transcoder:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.calls = 0

    def transcode(self, source: Path, destination: Path) -> None:
        self.calls += 1
        if self.error:
            destination.write_bytes(b"partial")
            raise self.error
        destination.write_bytes(b"telephone-audio")


class Publisher:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def publish(self, text: str, destination: Path) -> Path:
        self.calls.append(text)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(b"generated-intro")
        return destination


def service(app_config, tmp_path: Path, **kwargs) -> PodcastsService:
    return PodcastsService(
        app_config,
        kwargs.pop("publisher", Publisher()),
        logging.getLogger("test.podcasts"),
        library=kwargs.pop("library", PodcastLibrary(tmp_path / "library.sqlite3")),
        feed_client=kwargs.pop("feed_client", FeedClient()),
        downloader=kwargs.pop("downloader", Downloader()),
        transcoder=kwargs.pop("transcoder", Transcoder()),
        **kwargs,
    )


def test_multi_show_menu_audio_is_prepared_and_reused(app_config, tmp_path: Path) -> None:
    app_config.services["podcasts"]["shows"]["brains-on"] = {
        "enabled": True,
        "name": "Brains On!",
        "menu_digit": 2,
        "direct_extension": 615,
        "feed_url": "https://example.test/brains-on.xml",
        "cache_episode_count": 4,
    }
    publisher = Publisher()
    podcasts = service(app_config, tmp_path, publisher=publisher)

    assert podcasts.ensure_menu_audio() == app_config.system.audio_dir / "podcasts-menu.ulaw"
    assert publisher.calls == [
        "Welcome to the Kids Podcast Line. For Wow in the World, dial 1. "
        "For Brains On!, dial 2."
    ]

    assert podcasts.ensure_menu_audio() == app_config.system.audio_dir / "podcasts-menu.ulaw"
    assert len(publisher.calls) == 1


def test_random_multi_show_mode_does_not_generate_a_menu(app_config, tmp_path: Path) -> None:
    app_config.services["podcasts"]["multi_show_mode"] = "random"
    app_config.services["podcasts"]["shows"]["brains-on"] = {
        "enabled": True,
        "name": "Brains On!",
        "feed_url": "https://example.test/brains-on.xml",
        "cache_episode_count": 4,
    }
    publisher = Publisher()
    podcasts = service(app_config, tmp_path, publisher=publisher)

    assert podcasts.ensure_menu_audio() is None
    assert publisher.calls == []


def test_initial_refresh_populates_only_eligible_recent_episodes(app_config, tmp_path: Path) -> None:
    downloader = Downloader()
    podcasts = service(app_config, tmp_path, downloader=downloader)

    result = podcasts.refresh("wow-in-the-world")

    assert result.success is True
    assert result.feed_items == 3
    assert result.eligible == 2
    assert result.downloaded == 2
    assert downloader.calls == 2
    assert podcasts.library.stats("wow-in-the-world").cached == 2
    assert not list((app_config.system.media_dir / "podcasts").rglob(".fake-*.mp3"))


def test_keep_source_audio_retains_compressed_original_after_success(
    app_config, tmp_path: Path
) -> None:
    app_config.services["podcasts"]["shows"]["wow-in-the-world"]["keep_source_audio"] = True
    podcasts = service(app_config, tmp_path)

    result = podcasts.refresh("wow-in-the-world", limit=1)
    episode = podcasts.library.list("wow-in-the-world", cached_only=True)[0]

    assert result.success is True
    assert episode.local_source_filename is not None
    source = (
        app_config.system.media_dir / "podcasts" / "wow-in-the-world" / "source"
        / episode.local_source_filename
    )
    assert source.read_bytes() == b"compressed-podcast"
    assert episode.content_hash == hashlib.sha256(b"compressed-podcast").hexdigest()


def test_refresh_limit_and_unchanged_episode_avoid_regeneration(app_config, tmp_path: Path) -> None:
    downloader = Downloader()
    transcoder = Transcoder()
    publisher = Publisher()
    podcasts = service(
        app_config, tmp_path, downloader=downloader, transcoder=transcoder, publisher=publisher
    )
    first = podcasts.refresh("wow-in-the-world", limit=1)
    second = podcasts.refresh("wow-in-the-world", limit=1)

    assert first.downloaded == 1
    assert second.downloaded == 1
    assert second.unchanged == 1
    assert downloader.calls == 2
    assert transcoder.calls == 2
    third = podcasts.refresh("wow-in-the-world")
    assert third.downloaded == 0
    assert third.unchanged == 2
    assert downloader.calls == 2


def test_failed_feed_refresh_preserves_local_cache(app_config, tmp_path: Path) -> None:
    library = PodcastLibrary(tmp_path / "library.sqlite3")
    good = service(app_config, tmp_path, library=library)
    assert good.refresh("wow-in-the-world", limit=1).success is True
    episode = library.list("wow-in-the-world", cached_only=True)[0]
    audio_path = app_config.system.audio_dir / "podcasts" / "wow-in-the-world" / episode.asterisk_filename
    original = audio_path.read_bytes()
    failing = service(
        app_config, tmp_path, library=library,
        feed_client=FeedClient(error=TimeoutError("offline")),
    )

    result = failing.refresh("wow-in-the-world")

    assert result.success is False
    assert library.stats("wow-in-the-world").cached == 1
    assert audio_path.read_bytes() == original


def test_failed_media_download_does_not_create_playable_episode(app_config, tmp_path: Path) -> None:
    class FailedDownloader:
        def download(self, url: str, directory: Path, *, max_bytes: int):
            raise TimeoutError("download interrupted")

    podcasts = service(app_config, tmp_path, downloader=FailedDownloader())

    result = podcasts.refresh("wow-in-the-world", limit=1)

    assert result.success is False
    assert podcasts.library.stats("wow-in-the-world").cached == 0
    assert podcasts.select("wow-in-the-world") is None


def test_interrupted_stream_download_cleans_temporary_file(tmp_path: Path) -> None:
    class Response:
        url = "https://example.test/episode.mp3"
        headers: dict[str, str] = {}

        def raise_for_status(self) -> None:
            pass

        def iter_content(self, chunk_size: int):
            yield b"partial"
            raise TimeoutError("connection lost")

        def close(self) -> None:
            pass

    class Session:
        max_redirects = 0

        def get(self, url: str, **kwargs):
            return Response()

    directory = tmp_path / "source"
    with pytest.raises(TimeoutError, match="connection lost"):
        PodcastDownloader(Session()).download(
            "https://example.test/episode.mp3", directory, max_bytes=1_000_000
        )

    assert list(directory.iterdir()) == []


def test_failed_transcode_preserves_previous_valid_content(app_config, tmp_path: Path) -> None:
    library = PodcastLibrary(tmp_path / "library.sqlite3")
    original_service = service(app_config, tmp_path, library=library)
    assert original_service.refresh("wow-in-the-world", limit=1).success is True
    episode = library.list("wow-in-the-world", cached_only=True)[0]
    audio_path = app_config.system.audio_dir / "podcasts" / "wow-in-the-world" / episode.asterisk_filename
    original = audio_path.read_bytes()
    changed_feed = FIXTURE.replace(b"super-smell.mp3", b"super-smell-v2.mp3")
    failing = service(
        app_config, tmp_path, library=library, feed_client=FeedClient(changed_feed),
        transcoder=Transcoder(AudioError("decode failed")),
    )

    result = failing.refresh("wow-in-the-world", limit=1)

    assert result.success is False
    assert audio_path.read_bytes() == original
    stored = library.get("wow-in-the-world", episode.id)
    assert stored and stored.processed_media_url.endswith("super-smell.mp3")


def test_status_reporting_includes_cached_audio(app_config, tmp_path: Path, capsys) -> None:
    library = PodcastLibrary(app_config.system.temp_dir / "podcasts" / "library.sqlite3")
    library.initialize()
    ready(
        library,
        app_config.system.audio_dir / "podcasts" / "wow-in-the-world",
        candidate(1, published_at=1_700_000_000),
    )

    assert print_podcast_status(app_config) is True
    output = capsys.readouterr().out
    assert "Kids Podcast Line:" in output
    assert "multi-show mode: menu" in output
    assert "Wow in the World:" in output
    assert "1 cached episode" in output
    assert "audio: OK" in output
