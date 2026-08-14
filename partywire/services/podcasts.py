"""RSS podcast refresh, bounded caching, and local call selection."""

from __future__ import annotations

import calendar
import hashlib
import html
import logging
import os
import random
import re
import sqlite3
import tempfile
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Protocol
from urllib.parse import urlparse

import feedparser
import requests

from partywire import __version__
from partywire.audio import AudioError, AudioPublisher, SoxConverter, atomic_publish
from partywire.config import ConfigurationError, PartyWireConfig
from partywire.service import ServiceUnavailableError


# Publisher feeds can contain years of metadata even though Party Wire imports
# only a small recent window. Eight MB accommodates the configured ART19 feed
# while still providing a firm response ceiling on a Raspberry Pi.
MAX_FEED_BYTES = 8_000_000
MAX_MEDIA_BYTES = 250_000_000
MAX_REDIRECTS = 5
HTTP_TIMEOUT = (5.0, 30.0)
EPISODE_ID_RE = re.compile(r"[a-f0-9]{20}")
SHOW_ID_RE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?")
MENU_DIGIT_RE = re.compile(r"[1-9]")
DIRECT_EXTENSION_RE = re.compile(r"61[4-9]")


def _clean_text(value: Any, *, limit: int = 20_000) -> str:
    if not isinstance(value, str):
        return ""
    without_markup = re.sub(r"<[^>]*>", " ", value)
    return re.sub(r"\s+", " ", html.unescape(without_markup)).strip()[:limit]


def _duration_seconds(value: Any) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return max(0, int(value))
    parts = str(value).strip().split(":")
    try:
        numbers = [int(part) for part in parts]
    except ValueError:
        return None
    if not 1 <= len(numbers) <= 3 or any(number < 0 for number in numbers):
        return None
    total = 0
    for number in numbers:
        total = total * 60 + number
    return total


def _timestamp(entry: Any) -> float | None:
    parsed = entry.get("published_parsed") or entry.get("updated_parsed")
    if not parsed:
        return None
    try:
        return float(calendar.timegm(parsed))
    except (TypeError, ValueError, OverflowError):
        return None


def _episode_image(entry: Any) -> str | None:
    for key in ("itunes_image", "image"):
        value = entry.get(key)
        if isinstance(value, dict):
            candidate = value.get("href") or value.get("url")
            if candidate:
                return str(candidate)
    thumbnails = entry.get("media_thumbnail") or []
    if isinstance(thumbnails, list) and thumbnails and isinstance(thumbnails[0], dict):
        candidate = thumbnails[0].get("url")
        if candidate:
            return str(candidate)
    return None


def _enclosure(entry: Any) -> tuple[str, str | None] | None:
    candidates: list[Any] = []
    enclosures = entry.get("enclosures") or []
    if isinstance(enclosures, list):
        candidates.extend(enclosures)
    media = entry.get("media_content") or []
    if isinstance(media, list):
        candidates.extend(media)
    for item in candidates:
        if not isinstance(item, dict):
            continue
        url = item.get("href") or item.get("url")
        mime_type = item.get("type")
        if not url:
            continue
        parsed = urlparse(str(url))
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            continue
        if mime_type and not (
            str(mime_type).casefold().startswith("audio/")
            or str(mime_type).casefold() == "application/octet-stream"
        ):
            continue
        return str(url), str(mime_type) if mime_type else None
    return None


def _explicit_metadata(data: bytes) -> dict[str, str]:
    """Recover explicit=false values that feedparser normalizes to None."""
    values: dict[str, str] = {}
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return values
    for item in root.iter():
        if item.tag.rsplit("}", 1)[-1].casefold() not in {"item", "entry"}:
            continue
        source_key: str | None = None
        explicit_value: str | None = None
        for child in item.iter():
            local_name = child.tag.rsplit("}", 1)[-1].casefold()
            if local_name in {"guid", "id"} and child.text and child.text.strip():
                source_key = child.text.strip()
            elif local_name == "enclosure" and source_key is None:
                source_key = child.attrib.get("url") or child.attrib.get("href")
            elif local_name == "explicit" and child.text and child.text.strip():
                explicit_value = child.text.strip()
        if source_key and explicit_value is not None:
            values[source_key] = explicit_value
    return values


@dataclass(frozen=True)
class PodcastCandidate:
    id: str
    show_id: str
    source_guid: str | None
    source_key: str
    title: str
    published_at: float | None
    description: str
    source_url: str | None
    media_url: str
    media_mime_type: str | None
    duration_seconds: int | None
    explicit: str | None
    image_url: str | None


def parse_podcast_feed(data: bytes, show_id: str) -> tuple[str | None, list[PodcastCandidate]]:
    """Parse a feed while skipping malformed individual entries."""
    parsed = feedparser.parse(data)
    explicit_by_key = _explicit_metadata(data)
    show_title = _clean_text(parsed.feed.get("title"), limit=300) or None
    if parsed.get("bozo") and not parsed.entries:
        raise ValueError("Podcast response is not a usable RSS or Atom feed")
    candidates: list[PodcastCandidate] = []
    seen_keys: set[str] = set()
    for entry in parsed.entries:
        try:
            title = _clean_text(entry.get("title"), limit=500)
            enclosure = _enclosure(entry)
            if not title or enclosure is None:
                continue
            media_url, mime_type = enclosure
            raw_guid = entry.get("id") or entry.get("guid")
            source_guid = _clean_text(raw_guid, limit=2_000) or None
            # An enclosure URL is publisher-controlled and stable enough for the
            # fallback. A title alone is deliberately never used as identity.
            source_key = source_guid or media_url
            if source_key in seen_keys:
                continue
            seen_keys.add(source_key)
            digest = hashlib.sha256(
                f"{show_id}\0{source_key}".encode("utf-8")
            ).hexdigest()[:20]
            explicit_value = entry.get("itunes_explicit")
            if explicit_value is None:
                explicit_value = entry.get("explicit")
            if explicit_value is None:
                explicit_value = explicit_by_key.get(source_key)
            candidates.append(
                PodcastCandidate(
                    id=digest,
                    show_id=show_id,
                    source_guid=source_guid,
                    source_key=source_key,
                    title=title,
                    published_at=_timestamp(entry),
                    description=_clean_text(
                        entry.get("summary") or entry.get("description"), limit=20_000
                    ),
                    source_url=str(entry.get("link")) if entry.get("link") else None,
                    media_url=media_url,
                    media_mime_type=mime_type,
                    duration_seconds=_duration_seconds(
                        entry.get("itunes_duration") or entry.get("duration")
                    ),
                    explicit=str(explicit_value).casefold() if explicit_value is not None else None,
                    image_url=_episode_image(entry),
                )
            )
        except (TypeError, ValueError, OverflowError):
            continue
    candidates.sort(key=lambda item: (item.published_at or 0, item.id), reverse=True)
    return show_title, candidates


@dataclass(frozen=True)
class PodcastShowConfig:
    id: str
    enabled: bool
    name: str
    menu_digit: str | None
    direct_extension: str | None
    feed_url: str
    cache_episode_count: int
    keep_source_audio: bool
    include_title_patterns: tuple[str, ...]
    exclude_title_patterns: tuple[str, ...]
    max_media_bytes: int

    def accepts(self, title: str) -> bool:
        included = any(
            re.search(pattern, title, re.IGNORECASE)
            for pattern in self.include_title_patterns
        )
        excluded = any(
            re.search(pattern, title, re.IGNORECASE)
            for pattern in self.exclude_title_patterns
        )
        return included and not excluded


def podcast_settings(
    config: PartyWireConfig,
) -> tuple[dict[str, Any], dict[str, PodcastShowConfig]]:
    settings = config.service("podcasts")
    if not isinstance(settings.get("enabled", False), bool):
        raise ConfigurationError("services.podcasts.enabled must be true or false")
    try:
        recent = int(settings.get("recent_exclusion_count", 5))
    except (TypeError, ValueError) as exc:
        raise ConfigurationError(
            "services.podcasts.recent_exclusion_count must be an integer"
        ) from exc
    if not 0 <= recent <= 100:
        raise ConfigurationError(
            "services.podcasts.recent_exclusion_count must be between 0 and 100"
        )
    multi_show_mode = settings.get("multi_show_mode", "menu")
    if multi_show_mode not in {"menu", "random"}:
        raise ConfigurationError(
            "services.podcasts.multi_show_mode must be 'menu' or 'random'"
        )
    raw_shows = settings.get("shows")
    if not isinstance(raw_shows, dict) or not raw_shows:
        raise ConfigurationError("services.podcasts.shows must be a non-empty mapping")
    shows: dict[str, PodcastShowConfig] = {}
    for raw_id, raw in raw_shows.items():
        show_id = str(raw_id)
        if not SHOW_ID_RE.fullmatch(show_id) or not isinstance(raw, dict):
            raise ConfigurationError(f"Invalid podcast show configuration: {show_id}")
        feed_url = str(raw.get("feed_url", ""))
        parsed_url = urlparse(feed_url)
        if parsed_url.scheme != "https" or not parsed_url.netloc:
            raise ConfigurationError(
                f"services.podcasts.shows.{show_id}.feed_url must be an HTTPS URL"
            )
        try:
            cache_count = int(raw.get("cache_episode_count", 10))
            max_media_bytes = int(raw.get("max_media_bytes", MAX_MEDIA_BYTES))
        except (TypeError, ValueError) as exc:
            raise ConfigurationError(
                f"Podcast cache and download limits for {show_id} must be integers"
            ) from exc
        if not 1 <= cache_count <= 50:
            raise ConfigurationError(
                f"services.podcasts.shows.{show_id}.cache_episode_count must be between 1 and 50"
            )
        if not 1_000_000 <= max_media_bytes <= 1_000_000_000:
            raise ConfigurationError(
                f"services.podcasts.shows.{show_id}.max_media_bytes is outside the safe range"
            )
        includes = raw.get("include_title_patterns", [".*"])
        excludes = raw.get("exclude_title_patterns", [])
        if not isinstance(includes, list) or not includes or not isinstance(excludes, list):
            raise ConfigurationError(f"Podcast title filters for {show_id} must be lists")
        try:
            for pattern in [*includes, *excludes]:
                re.compile(str(pattern))
        except re.error as exc:
            raise ConfigurationError(f"Invalid podcast title filter for {show_id}: {exc}") from exc
        keep_source = raw.get("keep_source_audio", False)
        if not isinstance(keep_source, bool):
            raise ConfigurationError(
                f"services.podcasts.shows.{show_id}.keep_source_audio must be true or false"
            )
        raw_menu_digit = raw.get("menu_digit")
        menu_digit = None if raw_menu_digit is None else str(raw_menu_digit).strip()
        if menu_digit is not None and not MENU_DIGIT_RE.fullmatch(menu_digit):
            raise ConfigurationError(
                f"services.podcasts.shows.{show_id}.menu_digit must be one digit from 1 through 9"
            )
        raw_direct_extension = raw.get("direct_extension")
        direct_extension = (
            None if raw_direct_extension is None else str(raw_direct_extension).strip()
        )
        if (
            direct_extension is not None
            and not DIRECT_EXTENSION_RE.fullmatch(direct_extension)
        ):
            raise ConfigurationError(
                f"services.podcasts.shows.{show_id}.direct_extension must be from 614 through 619"
            )
        shows[show_id] = PodcastShowConfig(
            id=show_id,
            enabled=bool(raw.get("enabled", False)),
            name=str(raw.get("name") or show_id),
            menu_digit=menu_digit,
            direct_extension=direct_extension,
            feed_url=feed_url,
            cache_episode_count=cache_count,
            keep_source_audio=keep_source,
            include_title_patterns=tuple(str(value) for value in includes),
            exclude_title_patterns=tuple(str(value) for value in excludes),
            max_media_bytes=max_media_bytes,
        )
    default_show = str(settings.get("default_show", ""))
    if default_show not in shows:
        raise ConfigurationError("services.podcasts.default_show must name a configured show")
    enabled_shows = [show for show in shows.values() if show.enabled]
    if len(enabled_shows) > 1 and multi_show_mode == "menu":
        if any(show.menu_digit is None for show in enabled_shows):
            raise ConfigurationError(
                "Every enabled podcast show needs menu_digit when more than one show is enabled"
            )
        if any(show.direct_extension is None for show in enabled_shows):
            raise ConfigurationError(
                "Every enabled podcast show needs direct_extension when more than one "
                "show is enabled"
            )
    menu_digits = [show.menu_digit for show in enabled_shows if show.menu_digit is not None]
    if len(menu_digits) != len(set(menu_digits)):
        raise ConfigurationError("Enabled podcast shows must use unique menu_digit values")
    direct_extensions = [
        show.direct_extension
        for show in enabled_shows
        if show.direct_extension is not None
    ]
    if len(direct_extensions) != len(set(direct_extensions)):
        raise ConfigurationError(
            "Enabled podcast shows must use unique direct_extension values"
        )
    return settings, shows


class PodcastFeedClient:
    def __init__(self, session: requests.Session | None = None) -> None:
        self.session = session or requests.Session()
        self.session.max_redirects = MAX_REDIRECTS

    def fetch(self, url: str) -> bytes:
        response = self.session.get(
            url,
            headers={"User-Agent": f"PartyWire/{__version__} (+private podcast player)"},
            timeout=HTTP_TIMEOUT,
            stream=True,
            allow_redirects=True,
        )
        try:
            response.raise_for_status()
            final_url = str(getattr(response, "url", url))
            if urlparse(url).scheme == "https" and urlparse(final_url).scheme != "https":
                raise ValueError("Podcast feed redirected away from HTTPS")
            content_type = response.headers.get("Content-Type", "").partition(";")[0].strip()
            if content_type and content_type not in {
                "application/atom+xml",
                "application/rss+xml",
                "application/xml",
                "text/xml",
            }:
                raise ValueError(f"Podcast feed response is not XML ({content_type})")
            length = response.headers.get("Content-Length")
            if length and int(length) > MAX_FEED_BYTES:
                raise ValueError("Podcast feed exceeds response size limit")
            chunks: list[bytes] = []
            total = 0
            for chunk in response.iter_content(chunk_size=32_768):
                if not chunk:
                    continue
                total += len(chunk)
                if total > MAX_FEED_BYTES:
                    raise ValueError("Podcast feed exceeds response size limit")
                chunks.append(chunk)
            return b"".join(chunks)
        finally:
            response.close()


@dataclass(frozen=True)
class DownloadedMedia:
    path: Path
    content_hash: str
    mime_type: str | None


class PodcastDownloader:
    def __init__(self, session: requests.Session | None = None) -> None:
        self.session = session or requests.Session()
        self.session.max_redirects = MAX_REDIRECTS

    def download(self, url: str, directory: Path, *, max_bytes: int) -> DownloadedMedia:
        directory.mkdir(parents=True, exist_ok=True)
        suffix = Path(urlparse(url).path).suffix.lower()
        if not re.fullmatch(r"\.[a-z0-9]{1,8}", suffix):
            suffix = ".media"
        handle = tempfile.NamedTemporaryFile(
            prefix=".download-", suffix=suffix, dir=directory, delete=False
        )
        path = Path(handle.name)
        response = None
        try:
            response = self.session.get(
                url,
                headers={"User-Agent": f"PartyWire/{__version__} (+private podcast player)"},
                timeout=HTTP_TIMEOUT,
                stream=True,
                allow_redirects=True,
            )
            response.raise_for_status()
            final_url = str(getattr(response, "url", url))
            if urlparse(url).scheme == "https" and urlparse(final_url).scheme != "https":
                raise ValueError("Podcast media redirected away from HTTPS")
            response_type = response.headers.get("Content-Type", "").partition(";")[0].strip()
            if response_type and not (
                response_type.startswith("audio/")
                or response_type == "application/octet-stream"
            ):
                raise ValueError(f"Podcast media response is not audio ({response_type})")
            length = response.headers.get("Content-Length")
            if length and int(length) > max_bytes:
                raise ValueError("Podcast media exceeds configured size limit")
            digest = hashlib.sha256()
            total = 0
            for chunk in response.iter_content(chunk_size=128_000):
                if not chunk:
                    continue
                total += len(chunk)
                if total > max_bytes:
                    raise ValueError("Podcast media exceeds configured size limit")
                handle.write(chunk)
                digest.update(chunk)
            handle.flush()
            os.fsync(handle.fileno())
            if total == 0:
                raise ValueError("Podcast media download was empty")
            mime_type = response_type or None
            return DownloadedMedia(path, digest.hexdigest(), mime_type)
        except Exception:
            handle.close()
            path.unlink(missing_ok=True)
            raise
        finally:
            handle.close()
            if response is not None:
                response.close()


class EpisodeTranscoder(Protocol):
    def transcode(self, source: Path, destination: Path) -> None: ...


class FFmpegTranscoder:
    """Use Party Wire's shared long-form FFmpeg and SoX audio pipeline."""

    def __init__(
        self,
        converter: SoxConverter | None = None,
        *,
        ffmpeg_executable: str = "ffmpeg",
    ) -> None:
        self.converter = converter or SoxConverter()
        self.ffmpeg_executable = ffmpeg_executable

    def transcode(self, source: Path, destination: Path) -> None:
        self.converter.convert_long_form(
            source,
            destination,
            ffmpeg_executable=self.ffmpeg_executable,
        )
        # One second is a deliberately low floor, but catches empty/truncated output.
        if not destination.is_file() or destination.stat().st_size < 8_000:
            raise AudioError("Long-form pipeline produced invalid or empty podcast audio")


@dataclass(frozen=True)
class PodcastEpisode:
    id: str
    show_id: str
    source_guid: str | None
    source_key: str
    title: str
    published_at: float | None
    description: str
    source_url: str | None
    media_url: str
    media_mime_type: str | None
    duration_seconds: int | None
    explicit: str | None
    image_url: str | None
    local_source_filename: str | None
    asterisk_filename: str | None
    intro_filename: str | None
    content_hash: str | None
    processed_media_url: str | None
    intro_hash: str | None
    enabled: bool
    processing: bool
    downloaded_at: float | None
    created_at: float
    updated_at: float
    last_played_at: float | None
    play_count: int


@dataclass(frozen=True)
class PodcastStats:
    total: int
    enabled: int
    cached: int
    newest_published_at: float | None
    last_refresh_at: float | None
    last_played_at: float | None


class PodcastLibrary:
    def __init__(self, path: Path, *, clock: Callable[[], float] = time.time) -> None:
        self.path = path
        self.clock = clock

    def _connect(self, *, writable: bool = True) -> sqlite3.Connection:
        if writable:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            connection = sqlite3.connect(self.path, timeout=5.0)
        else:
            connection = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True, timeout=5.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 5000")
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def initialize(self) -> None:
        with self._connect() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS podcast_episodes (
                    id TEXT PRIMARY KEY,
                    show_id TEXT NOT NULL,
                    source_guid TEXT,
                    source_key TEXT NOT NULL,
                    title TEXT NOT NULL,
                    published_at REAL,
                    description TEXT NOT NULL DEFAULT '',
                    source_url TEXT,
                    media_url TEXT NOT NULL,
                    media_mime_type TEXT,
                    duration_seconds INTEGER,
                    explicit TEXT,
                    image_url TEXT,
                    local_source_filename TEXT,
                    asterisk_filename TEXT,
                    intro_filename TEXT,
                    content_hash TEXT,
                    processed_media_url TEXT,
                    intro_hash TEXT,
                    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
                    processing INTEGER NOT NULL DEFAULT 0 CHECK (processing IN (0, 1)),
                    downloaded_at REAL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    last_played_at REAL,
                    play_count INTEGER NOT NULL DEFAULT 0,
                    UNIQUE(show_id, source_key)
                );
                CREATE INDEX IF NOT EXISTS podcast_episodes_select_idx
                    ON podcast_episodes(show_id, enabled, play_count);
                CREATE TABLE IF NOT EXISTS podcast_playback_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    show_id TEXT NOT NULL,
                    episode_id TEXT NOT NULL REFERENCES podcast_episodes(id) ON DELETE CASCADE,
                    played_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS podcast_history_recent_idx
                    ON podcast_playback_history(show_id, id DESC);
                CREATE TABLE IF NOT EXISTS podcast_state (
                    show_id TEXT NOT NULL,
                    key TEXT NOT NULL,
                    value TEXT NOT NULL,
                    PRIMARY KEY(show_id, key)
                );
                """
            )
            columns = {
                str(row["name"])
                for row in connection.execute("PRAGMA table_info(podcast_episodes)")
            }
            if "processed_media_url" not in columns:
                connection.execute(
                    "ALTER TABLE podcast_episodes ADD COLUMN processed_media_url TEXT"
                )

    @staticmethod
    def _episode(row: sqlite3.Row) -> PodcastEpisode:
        def optional_text(name: str) -> str | None:
            return str(row[name]) if row[name] is not None else None

        def optional_float(name: str) -> float | None:
            return float(row[name]) if row[name] is not None else None

        return PodcastEpisode(
            id=str(row["id"]), show_id=str(row["show_id"]),
            source_guid=optional_text("source_guid"), source_key=str(row["source_key"]),
            title=str(row["title"]), published_at=optional_float("published_at"),
            description=str(row["description"]), source_url=optional_text("source_url"),
            media_url=str(row["media_url"]), media_mime_type=optional_text("media_mime_type"),
            duration_seconds=(
                int(row["duration_seconds"])
                if row["duration_seconds"] is not None
                else None
            ),
            explicit=optional_text("explicit"), image_url=optional_text("image_url"),
            local_source_filename=optional_text("local_source_filename"),
            asterisk_filename=optional_text("asterisk_filename"),
            intro_filename=optional_text("intro_filename"),
            content_hash=optional_text("content_hash"),
            processed_media_url=optional_text("processed_media_url"),
            intro_hash=optional_text("intro_hash"), enabled=bool(row["enabled"]),
            processing=bool(row["processing"]), downloaded_at=optional_float("downloaded_at"),
            created_at=float(row["created_at"]), updated_at=float(row["updated_at"]),
            last_played_at=optional_float("last_played_at"), play_count=int(row["play_count"]),
        )

    def get(self, show_id: str, episode_id: str) -> PodcastEpisode | None:
        if not self.path.exists():
            return None
        with self._connect(writable=False) as connection:
            row = connection.execute(
                "SELECT * FROM podcast_episodes WHERE show_id = ? AND id = ?",
                (show_id, episode_id),
            ).fetchone()
        return self._episode(row) if row else None

    def upsert(self, candidate: PodcastCandidate) -> PodcastEpisode:
        now = self.clock()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO podcast_episodes
                    (id, show_id, source_guid, source_key, title, published_at, description,
                     source_url, media_url, media_mime_type, duration_seconds, explicit,
                     image_url, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    source_guid=excluded.source_guid, title=excluded.title,
                    published_at=excluded.published_at, description=excluded.description,
                    source_url=excluded.source_url, media_url=excluded.media_url,
                    media_mime_type=excluded.media_mime_type,
                    duration_seconds=excluded.duration_seconds, explicit=excluded.explicit,
                    image_url=excluded.image_url, updated_at=excluded.updated_at
                """,
                (
                    candidate.id, candidate.show_id, candidate.source_guid,
                    candidate.source_key, candidate.title, candidate.published_at,
                    candidate.description, candidate.source_url, candidate.media_url,
                    candidate.media_mime_type, candidate.duration_seconds,
                    candidate.explicit, candidate.image_url, now, now,
                ),
            )
            row = connection.execute(
                "SELECT * FROM podcast_episodes WHERE id = ?", (candidate.id,)
            ).fetchone()
        assert row is not None
        return self._episode(row)

    def list(self, show_id: str, *, cached_only: bool = False) -> list[PodcastEpisode]:
        if not self.path.exists():
            return []
        cached_clause = " AND asterisk_filename IS NOT NULL" if cached_only else ""
        with self._connect(writable=False) as connection:
            rows = connection.execute(
                f"SELECT * FROM podcast_episodes WHERE show_id = ?{cached_clause} "  # noqa: S608
                "ORDER BY COALESCE(published_at, 0) DESC, id",
                (show_id,),
            ).fetchall()
        return [self._episode(row) for row in rows]

    def set_processing(self, show_id: str, episode_id: str, processing: bool) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE podcast_episodes SET processing = ?, updated_at = ? "
                "WHERE show_id = ? AND id = ?",
                (int(processing), self.clock(), show_id, episode_id),
            )

    def mark_ready(
        self, show_id: str, episode_id: str, *, source_filename: str | None,
        asterisk_filename: str, intro_filename: str, content_hash: str,
        intro_hash: str,
    ) -> None:
        now = self.clock()
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE podcast_episodes SET local_source_filename = ?,
                    asterisk_filename = ?, intro_filename = ?, content_hash = ?,
                    processed_media_url = media_url, intro_hash = ?, downloaded_at = ?,
                    processing = 0, updated_at = ?
                WHERE show_id = ? AND id = ?
                """,
                (source_filename, asterisk_filename, intro_filename, content_hash,
                 intro_hash, now, now, show_id, episode_id),
            )

    def update_intro(self, show_id: str, episode_id: str, filename: str, intro_hash: str) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE podcast_episodes SET intro_filename = ?, intro_hash = ?, updated_at = ? "
                "WHERE show_id = ? AND id = ?",
                (filename, intro_hash, self.clock(), show_id, episode_id),
            )

    def set_enabled(self, show_id: str, episode_id: str, enabled: bool) -> bool:
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE podcast_episodes SET enabled = ?, updated_at = ? "
                "WHERE show_id = ? AND id = ?",
                (int(enabled), self.clock(), show_id, episode_id),
            )
        return cursor.rowcount == 1

    def set_state(self, show_id: str, key: str, value: str) -> None:
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO podcast_state(show_id, key, value) VALUES (?, ?, ?) "
                "ON CONFLICT(show_id, key) DO UPDATE SET value = excluded.value",
                (show_id, key, value),
            )

    def stats(self, show_id: str) -> PodcastStats:
        if not self.path.exists():
            return PodcastStats(0, 0, 0, None, None, None)
        try:
            with self._connect(writable=False) as connection:
                row = connection.execute(
                    """
                    SELECT COUNT(*) total,
                        SUM(CASE WHEN enabled = 1 THEN 1 ELSE 0 END) enabled,
                        SUM(CASE WHEN asterisk_filename IS NOT NULL AND intro_filename IS NOT NULL
                            THEN 1 ELSE 0 END) cached,
                        MAX(CASE WHEN asterisk_filename IS NOT NULL THEN published_at END) newest,
                        MAX(last_played_at) last_played
                    FROM podcast_episodes WHERE show_id = ?
                    """, (show_id,),
                ).fetchone()
                state = connection.execute(
                    "SELECT value FROM podcast_state WHERE show_id = ? AND key = 'last_refresh_at'",
                    (show_id,),
                ).fetchone()
        except sqlite3.DatabaseError:
            return PodcastStats(0, 0, 0, None, None, None)
        return PodcastStats(
            int(row["total"] or 0), int(row["enabled"] or 0), int(row["cached"] or 0),
            float(row["newest"]) if row["newest"] is not None else None,
            float(state["value"]) if state else None,
            float(row["last_played"]) if row["last_played"] is not None else None,
        )

    def select(
        self, show_id: str, *, recent_exclusion_count: int, audio_root: Path,
        record_play: bool = True,
        chooser: Callable[[list[PodcastEpisode]], PodcastEpisode] = random.choice,
    ) -> PodcastEpisode | None:
        if not self.path.exists():
            return None
        with self._connect(writable=record_play) as connection:
            if record_play:
                connection.execute("BEGIN IMMEDIATE")
            rows = connection.execute(
                "SELECT * FROM podcast_episodes WHERE show_id = ? AND enabled = 1 "
                "AND processing = 0 AND asterisk_filename IS NOT NULL "
                "AND intro_filename IS NOT NULL", (show_id,),
            ).fetchall()
            items = [self._episode(row) for row in rows]
            items = [
                item for item in items
                if item.asterisk_filename and item.intro_filename
                and (audio_root / item.asterisk_filename).is_file()
                and (audio_root / item.asterisk_filename).stat().st_size > 0
                and (audio_root / item.intro_filename).is_file()
                and (audio_root / item.intro_filename).stat().st_size > 0
            ]
            if not items:
                return None
            exclusion_limit = min(max(0, recent_exclusion_count), len(items) - 1)
            recent_ids: set[str] = set()
            if exclusion_limit:
                recent = connection.execute(
                    """
                    SELECT episode_id FROM podcast_playback_history WHERE show_id = ?
                    GROUP BY episode_id ORDER BY MAX(id) DESC LIMIT ?
                    """, (show_id, exclusion_limit),
                ).fetchall()
                recent_ids = {str(row["episode_id"]) for row in recent}
            eligible = [item for item in items if item.id not in recent_ids] or items
            lowest_count = min(item.play_count for item in eligible)
            selected = chooser([item for item in eligible if item.play_count == lowest_count])
            if record_play:
                played_at = self.clock()
                connection.execute(
                    "UPDATE podcast_episodes SET play_count = play_count + 1, "
                    "last_played_at = ?, updated_at = ? WHERE id = ?",
                    (played_at, played_at, selected.id),
                )
                connection.execute(
                    "INSERT INTO podcast_playback_history(show_id, episode_id, played_at) "
                    "VALUES (?, ?, ?)", (show_id, selected.id, played_at),
                )
                connection.execute(
                    """
                    DELETE FROM podcast_playback_history WHERE show_id = ? AND id NOT IN (
                        SELECT id FROM podcast_playback_history WHERE show_id = ?
                        ORDER BY id DESC LIMIT 1000)
                    """, (show_id, show_id),
                )
                connection.commit()
                selected = replace(selected, play_count=selected.play_count + 1,
                                   last_played_at=played_at, updated_at=played_at)
            return selected

    def eviction_candidates(self, show_id: str, keep_count: int) -> list[PodcastEpisode]:
        items = [item for item in self.list(show_id, cached_only=True) if not item.processing]
        enabled = [item for item in items if item.enabled]
        disabled = [item for item in items if not item.enabled]
        return [*disabled, *enabled[keep_count:]]

    def archive_media(self, show_id: str, episode_id: str) -> bool:
        """Drop cache references while retaining episode metadata and history."""
        with self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE podcast_episodes SET local_source_filename = NULL,
                    asterisk_filename = NULL, intro_filename = NULL,
                    content_hash = NULL, processed_media_url = NULL,
                    intro_hash = NULL, downloaded_at = NULL, updated_at = ?
                WHERE show_id = ? AND id = ? AND processing = 0
                """,
                (self.clock(), show_id, episode_id),
            )
        return cursor.rowcount == 1


def intro_text(show_name: str, episode_title: str, *, max_title_length: int = 160) -> str:
    title = _clean_text(episode_title, limit=max_title_length + 1)
    if len(title) > max_title_length:
        shortened = title[: max_title_length - 1].rsplit(" ", 1)[0].rstrip(" ,;:-")
        title = (shortened or title[: max_title_length - 1]).rstrip() + "…"
    return f"You're listening to {show_name}. Today's episode is: {title}."


def _intro_hash(config: PartyWireConfig, text: str) -> str:
    profile = (
        f"1\0{text}\0{config.tts.provider}\0{config.tts.voice}\0"
        f"{config.tts.rate}\0{config.tts.length_scale}"
    )
    return hashlib.sha256(profile.encode("utf-8")).hexdigest()


def menu_text(shows: list[PodcastShowConfig]) -> str:
    """Build the stable prompt spoken before Asterisk collects one menu digit."""
    ordered = sorted(shows, key=lambda show: int(show.menu_digit or "0"))
    choices = " ".join(
        f"For {show.name}, dial {show.menu_digit}." for show in ordered
    )
    return f"Welcome to the Kids Podcast Line. {choices}"


def asterisk_paths(show_id: str, episode: PodcastEpisode) -> tuple[str, str]:
    if not SHOW_ID_RE.fullmatch(show_id) or episode.show_id != show_id:
        raise ValueError("Podcast show ID is unsafe")
    if not EPISODE_ID_RE.fullmatch(episode.id):
        raise ValueError("Podcast episode ID is unsafe")
    if episode.asterisk_filename != f"{episode.id}.ulaw":
        raise ValueError("Podcast audio filename is not canonical")
    if episode.intro_filename != f"intros/{episode.id}.ulaw":
        raise ValueError("Podcast intro filename is not canonical")
    base = f"partywire/podcasts/{show_id}"
    return f"{base}/intros/{episode.id}", f"{base}/{episode.id}"


@dataclass(frozen=True)
class PodcastRefreshResult:
    success: bool
    shows: int = 0
    feed_items: int = 0
    eligible: int = 0
    downloaded: int = 0
    unchanged: int = 0
    failed: int = 0
    evicted: int = 0


class PodcastsService:
    name = "podcasts"
    failure_text = (
        "The Party Wire podcast line is temporarily unavailable. Please try again later."
    )

    def __init__(
        self, config: PartyWireConfig, publisher: AudioPublisher | None,
        logger: logging.Logger, *, feed_client: PodcastFeedClient | None = None,
        downloader: PodcastDownloader | None = None,
        transcoder: EpisodeTranscoder | None = None,
        library: PodcastLibrary | None = None,
    ) -> None:
        self.config = config
        self.settings, self.shows = podcast_settings(config)
        self.publisher = publisher
        self.logger = logger
        self.feed_client = feed_client or PodcastFeedClient()
        self.downloader = downloader or PodcastDownloader()
        self.transcoder = transcoder or FFmpegTranscoder()
        self.cache_dir = config.system.temp_dir / "podcasts"
        self.library = library or PodcastLibrary(self.cache_dir / "library.sqlite3")
        self.audio_root = config.system.audio_dir / "podcasts"
        media_root = config.system.media_dir or config.source_path.parent.parent / "media"
        self.media_root = media_root / "podcasts"

    @property
    def enabled(self) -> bool:
        return bool(self.settings.get("enabled", False))

    @property
    def recent_exclusion_count(self) -> int:
        return int(self.settings.get("recent_exclusion_count", 5))

    @property
    def multi_show_mode(self) -> str:
        return str(self.settings.get("multi_show_mode", "menu"))

    @property
    def default_show(self) -> str:
        return str(self.settings["default_show"])

    @property
    def unavailable_path(self) -> Path:
        return self.config.system.audio_dir / "podcasts-unavailable.ulaw"

    @property
    def menu_path(self) -> Path:
        return self.config.system.audio_dir / "podcasts-menu.ulaw"

    @property
    def menu_hash_path(self) -> Path:
        return self.cache_dir / "menu.sha256"

    @property
    def enabled_shows(self) -> list[PodcastShowConfig]:
        return [show for show in self.shows.values() if show.enabled]

    def require_show(self, show_id: str | None, *, enabled: bool = False) -> PodcastShowConfig:
        selected = show_id or self.default_show
        show = self.shows.get(selected)
        if show is None:
            raise ConfigurationError(f"Unknown configured podcast show: {selected}")
        if enabled and (not self.enabled or not show.enabled):
            raise ServiceUnavailableError(f"Podcast show '{selected}' is disabled")
        return show

    def ensure_unavailable_audio(self) -> None:
        if self.unavailable_path.is_file() and self.unavailable_path.stat().st_size > 0:
            return
        if self.publisher is None:
            raise RuntimeError("TTS publisher is required to create the podcast fallback prompt")
        self.publisher.publish(self.failure_text, self.unavailable_path)

    def ensure_menu_audio(self) -> Path | None:
        enabled_shows = self.enabled_shows
        if len(enabled_shows) <= 1 or self.multi_show_mode != "menu":
            return None
        text = menu_text(enabled_shows)
        digest = _intro_hash(self.config, text)
        try:
            current_digest = self.menu_hash_path.read_text(encoding="utf-8").strip()
        except OSError:
            current_digest = ""
        if (
            current_digest == digest
            and self.menu_path.is_file()
            and self.menu_path.stat().st_size > 0
        ):
            return self.menu_path
        if self.publisher is None:
            raise RuntimeError("TTS publisher is required to create the podcast menu prompt")
        self.publisher.publish(text, self.menu_path)
        self.menu_hash_path.parent.mkdir(parents=True, exist_ok=True)
        self.menu_hash_path.write_text(f"{digest}\n", encoding="utf-8")
        return self.menu_path

    def _episode_ready(self, show: PodcastShowConfig, episode: PodcastEpisode) -> bool:
        if not episode.asterisk_filename or not episode.intro_filename:
            return False
        root = self.audio_root / show.id
        return (
            (root / episode.asterisk_filename).is_file()
            and (root / episode.asterisk_filename).stat().st_size > 0
            and (root / episode.intro_filename).is_file()
            and (root / episode.intro_filename).stat().st_size > 0
        )

    def _publish_intro(self, show: PodcastShowConfig, episode: PodcastEpisode) -> tuple[str, str]:
        text = intro_text(show.name, episode.title)
        digest = _intro_hash(self.config, text)
        filename = f"intros/{episode.id}.ulaw"
        destination = self.audio_root / show.id / filename
        if (
            episode.intro_hash == digest
            and destination.is_file()
            and destination.stat().st_size > 0
        ):
            return filename, digest
        if self.publisher is None:
            raise RuntimeError("TTS publisher is required to generate podcast intros")
        self.publisher.publish(text, destination)
        return filename, digest

    def _process(self, show: PodcastShowConfig, episode: PodcastEpisode) -> None:
        source_dir = self.media_root / show.id / "source"
        audio_dir = self.audio_root / show.id
        audio_dir.mkdir(parents=True, exist_ok=True)
        self.library.set_processing(show.id, episode.id, True)
        downloaded: DownloadedMedia | None = None
        temporary_ulaw: Path | None = None
        source_content_hash: str | None = None
        try:
            downloaded = self.downloader.download(
                episode.media_url, source_dir, max_bytes=show.max_media_bytes
            )
            source_content_hash = downloaded.content_hash
            with tempfile.NamedTemporaryFile(
                prefix=f".{episode.id}-", suffix=".ulaw", dir=audio_dir, delete=False
            ) as handle:
                temporary_ulaw = Path(handle.name)
            temporary_ulaw.unlink(missing_ok=True)
            self.transcoder.transcode(downloaded.path, temporary_ulaw)
            if not temporary_ulaw.is_file() or temporary_ulaw.stat().st_size == 0:
                raise AudioError("Podcast transcoder produced no audio")
            intro_filename, digest = self._publish_intro(show, episode)
            destination = audio_dir / f"{episode.id}.ulaw"
            atomic_publish(temporary_ulaw, destination)
            temporary_ulaw = None
            source_filename: str | None = None
            if show.keep_source_audio:
                suffix = downloaded.path.suffix if downloaded.path.suffix != ".media" else ".bin"
                source_name = f"{episode.id}{suffix}"
                atomic_publish(downloaded.path, source_dir / source_name)
                source_filename = source_name
                downloaded = None
            self.library.mark_ready(
                show.id, episode.id, source_filename=source_filename,
                asterisk_filename=f"{episode.id}.ulaw", intro_filename=intro_filename,
                content_hash=source_content_hash or self._file_hash(destination),
                intro_hash=digest,
            )
        finally:
            if temporary_ulaw is not None:
                temporary_ulaw.unlink(missing_ok=True)
            if downloaded is not None:
                downloaded.path.unlink(missing_ok=True)
            self.library.set_processing(show.id, episode.id, False)

    @staticmethod
    def _file_hash(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(128_000), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def _evict(self, show: PodcastShowConfig) -> int:
        removed = 0
        for episode in self.library.eviction_candidates(show.id, show.cache_episode_count):
            audio_root = self.audio_root / show.id
            source_root = self.media_root / show.id / "source"
            paths = [
                audio_root / episode.asterisk_filename if episode.asterisk_filename else None,
                audio_root / episode.intro_filename if episode.intro_filename else None,
                (
                    source_root / episode.local_source_filename
                    if episode.local_source_filename
                    else None
                ),
            ]
            if self.library.archive_media(show.id, episode.id):
                for path in paths:
                    if path is not None:
                        path.unlink(missing_ok=True)
                removed += 1
        return removed

    def refresh(
        self, show_id: str | None = None, *, limit: int | None = None
    ) -> PodcastRefreshResult:
        if not self.enabled:
            raise ServiceUnavailableError("Service 'podcasts' is disabled")
        if limit is not None and not 1 <= limit <= 50:
            raise ConfigurationError("Podcast refresh limit must be between 1 and 50")
        self.library.initialize()
        self.ensure_unavailable_audio()
        self.ensure_menu_audio()
        selected_shows = [self.require_show(show_id, enabled=True)] if show_id else [
            show for show in self.shows.values() if show.enabled
        ]
        totals = PodcastRefreshResult(success=True)
        for show in selected_shows:
            feed_items = eligible = downloaded_count = unchanged = failures = 0
            try:
                feed_data = self.feed_client.fetch(show.feed_url)
                _, entries = parse_podcast_feed(feed_data, show.id)
                feed_items = len(entries)
                filtered = [entry for entry in entries if show.accepts(entry.title)]
                eligible = len(filtered)
                attempts = ready_count = 0
                for candidate in filtered:
                    episode = self.library.upsert(candidate)
                    if not episode.enabled:
                        continue
                    if (
                        self._episode_ready(show, episode)
                        and episode.processed_media_url == candidate.media_url
                    ):
                        try:
                            filename, digest = self._publish_intro(show, episode)
                            self.library.update_intro(show.id, episode.id, filename, digest)
                            unchanged += 1
                            ready_count += 1
                        except Exception as exc:
                            failures += 1
                            self.logger.error(
                                "Podcast intro refresh failed for %s: %s",
                                episode.id,
                                exc,
                            )
                        if ready_count >= show.cache_episode_count:
                            break
                        continue
                    if limit is not None and attempts >= limit:
                        break
                    attempts += 1
                    try:
                        self._process(show, episode)
                        downloaded_count += 1
                        ready_count += 1
                    except Exception as exc:
                        failures += 1
                        self.logger.error(
                            "Podcast episode processing failed for %s/%s: %s",
                            show.id, episode.id, exc,
                        )
                    if ready_count >= show.cache_episode_count:
                        break
                self.library.set_state(show.id, "last_refresh_at", str(time.time()))
                evicted = self._evict(show)
            except Exception as exc:
                failures += 1
                evicted = 0
                self.logger.error(
                    "Podcast feed refresh failed for %s; preserving local cache: %s",
                    show.id, exc,
                )
            totals = PodcastRefreshResult(
                success=totals.success and failures == 0,
                shows=totals.shows + 1,
                feed_items=totals.feed_items + feed_items,
                eligible=totals.eligible + eligible,
                downloaded=totals.downloaded + downloaded_count,
                unchanged=totals.unchanged + unchanged,
                failed=totals.failed + failures,
                evicted=totals.evicted + evicted,
            )
        return totals

    def select(
        self, show_id: str | None = None, *, record_play: bool = True
    ) -> PodcastEpisode | None:
        show = self.require_show(show_id, enabled=True)
        return self.library.select(
            show.id, recent_exclusion_count=self.recent_exclusion_count,
            audio_root=self.audio_root / show.id, record_play=record_play,
        )
