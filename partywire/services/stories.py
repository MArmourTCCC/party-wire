"""Dial-a-Story discovery, import, storage budgeting, and local selection."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
import tempfile
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlparse

import requests

from partywire import __version__
from partywire.audio import AudioPublisher, SoxConverter, atomic_publish
from partywire.config import ConfigurationError, PartyWireConfig
from partywire.content import ContentItem, ContentLibrary
from partywire.service import ServiceUnavailableError


LIBRIVOX_API_URL = "https://librivox.org/api/feed/audiobooks"
MAX_METADATA_BYTES = 2_000_000
INTRO_ESTIMATE_BYTES = 256_000
TELEPHONE_BYTES_PER_SECOND = 8_000
DECODED_PCM_BYTES_PER_SECOND = 96_000
MINIMUM_AUDIO_DURATION_RATIO = 0.8
MAXIMUM_AUDIO_DURATION_RATIO = 1.2


def normalize_story_text(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    text = unicodedata.normalize("NFKC", value)
    return re.sub(r"\s+", " ", text).strip()


def story_content_hash(title: str, author: str | None) -> str:
    canonical = "\n".join((title.casefold(), (author or "").casefold()))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _names(records: Any, *, reader: bool = False) -> str | None:
    if not isinstance(records, list):
        return None
    names: list[str] = []
    for record in records:
        if not isinstance(record, dict):
            continue
        if reader:
            name = normalize_story_text(record.get("display_name"))
        else:
            name = normalize_story_text(
                " ".join(
                    part
                    for part in (
                        str(record.get("first_name", "")),
                        str(record.get("last_name", "")),
                    )
                    if part
                )
            )
        if name and name not in names:
            names.append(name)
    return ", ".join(names) or None


@dataclass(frozen=True)
class StoryCandidate:
    source_id: str
    title: str
    author: str | None
    narrator: str | None
    collection: str | None
    category: str | None
    duration_seconds: int
    language: str
    source_page_url: str
    audio_source_url: str
    content_hash: str


def candidates_from_librivox_book(payload: Any) -> list[StoryCandidate]:
    """Parse one extended LibriVox API book record into self-contained tracks."""
    if not isinstance(payload, dict):
        return []
    collection = normalize_story_text(payload.get("title")) or None
    source_page = normalize_story_text(payload.get("url_librivox"))
    book_language = normalize_story_text(payload.get("language"))
    book_author = _names(payload.get("authors"))
    candidates: list[StoryCandidate] = []
    sections = payload.get("sections")
    if not isinstance(sections, list):
        return []
    for section in sections:
        if not isinstance(section, dict):
            continue
        source_id = normalize_story_text(section.get("id"))
        title = normalize_story_text(section.get("title"))
        language = normalize_story_text(section.get("language")) or book_language
        audio_url = normalize_story_text(section.get("listen_url"))
        author = _names(section.get("authors")) or book_author
        narrator = _names(section.get("readers"), reader=True)
        try:
            duration = int(section.get("playtime", 0))
        except (TypeError, ValueError):
            duration = 0
        if not source_id or not title or duration <= 0 or not audio_url:
            continue
        if urlparse(audio_url).scheme != "https":
            continue
        candidates.append(
            StoryCandidate(
                source_id=source_id,
                title=title,
                author=author,
                narrator=narrator,
                collection=collection,
                category="children",
                duration_seconds=duration,
                language=language,
                source_page_url=source_page,
                audio_source_url=audio_url,
                content_hash=story_content_hash(title, author),
            )
        )
    return candidates


class StoryProvider(Protocol):
    def discover(self, settings: dict[str, Any]) -> list[StoryCandidate]: ...


class LibriVoxProvider:
    """Use the official structured API and only operator-approved collections."""

    def __init__(self, session: requests.Session | None = None) -> None:
        self.session = session or requests.Session()

    def discover(self, settings: dict[str, Any]) -> list[StoryCandidate]:
        collection_ids = settings.get("collection_ids", [])
        if not isinstance(collection_ids, list):
            raise ConfigurationError("services.stories.collection_ids must be a list")
        candidates: list[StoryCandidate] = []
        for collection_id in collection_ids:
            response = self.session.get(
                LIBRIVOX_API_URL,
                params={"id": str(collection_id), "extended": 1, "format": "json"},
                headers={
                    "User-Agent": f"PartyWire/{__version__} (+local family telephone service)"
                },
                timeout=(5, 20),
                stream=True,
            )
            try:
                response.raise_for_status()
                final_url = str(getattr(response, "url", LIBRIVOX_API_URL))
                if urlparse(final_url).scheme != "https":
                    raise ValueError("LibriVox metadata redirected away from HTTPS")
                length = response.headers.get("Content-Length")
                if length and int(length) > MAX_METADATA_BYTES:
                    raise ValueError("LibriVox metadata response exceeds size limit")
                chunks: list[bytes] = []
                total = 0
                for chunk in response.iter_content(chunk_size=16_384):
                    total += len(chunk)
                    if total > MAX_METADATA_BYTES:
                        raise ValueError("LibriVox metadata response exceeds size limit")
                    chunks.append(chunk)
                document = json.loads(b"".join(chunks))
            finally:
                response.close()
            books = document.get("books") if isinstance(document, dict) else None
            if not isinstance(books, list):
                raise ValueError("LibriVox response does not contain a book list")
            for book in books:
                candidates.extend(candidates_from_librivox_book(book))
        return candidates


@dataclass(frozen=True)
class StoryRefreshResult:
    success: bool
    discovered: int = 0
    accepted: int = 0
    rejected: int = 0
    duplicates: int = 0
    imported: int = 0
    failures: int = 0
    storage_skips: int = 0


@dataclass(frozen=True)
class StoryStorageStats:
    source_bytes: int
    telephone_bytes: int
    library_bytes: int
    limit_bytes: int
    disk_free_bytes: int
    minimum_free_bytes: int


def _tree_size(path: Path) -> int:
    if not path.is_dir():
        return 0
    total = 0
    for item in path.rglob("*"):
        try:
            if item.is_file():
                total += item.stat().st_size
        except OSError:
            continue
    return total


def format_bytes(value: int) -> str:
    amount = float(value)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if amount < 1024 or unit == "TB":
            return f"{amount:.1f} {unit}" if unit != "B" else f"{int(amount)} B"
        amount /= 1024
    return f"{amount:.1f} TB"


class StorageLimitError(RuntimeError):
    pass


def valid_story_audio(item: ContentItem, path: Path) -> bool:
    """Validate raw mu-law size against catalog duration, not just existence."""
    if item.duration_seconds is None or item.duration_seconds <= 0:
        return False
    try:
        actual = path.stat().st_size if path.is_file() else 0
    except OSError:
        return False
    expected = item.duration_seconds * TELEPHONE_BYTES_PER_SECOND
    return (
        expected * MINIMUM_AUDIO_DURATION_RATIO
        <= actual
        <= expected * MAXIMUM_AUDIO_DURATION_RATIO
    )


class StoriesService:
    name = "stories"
    failure_text = (
        "The Party Wire story line is temporarily unavailable. Please try again later."
    )

    def __init__(
        self,
        config: PartyWireConfig,
        publisher: AudioPublisher | None,
        logger: logging.Logger,
        *,
        provider: StoryProvider | None = None,
        library: ContentLibrary | None = None,
        converter: SoxConverter | None = None,
        session: requests.Session | None = None,
    ) -> None:
        self.config = config
        self.settings = config.service(self.name)
        self.publisher = publisher
        self.logger = logger
        self.provider = provider or LibriVoxProvider(session)
        self.converter = converter or SoxConverter()
        self.library_dir = config.system.temp_dir / "stories"
        self.library = library or ContentLibrary(self.library_dir / "library.sqlite3")
        media_root = config.system.media_dir or config.source_path.parent.parent / "media"
        self.source_dir = media_root / "stories" / "source"
        self.audio_dir = config.system.audio_dir / "stories"
        self.intro_dir = self.audio_dir / "intros"
        self.session = session or requests.Session()
        self._validate_settings()

    @property
    def enabled(self) -> bool:
        return bool(self.settings.get("enabled", False))

    @property
    def keep_source_audio(self) -> bool:
        return bool(self.settings.get("keep_source_audio", False))

    @property
    def outro_text(self) -> str:
        return str(
            self.settings.get(
                "outro_text", "Thanks for calling Party Wire. Goodbye."
            )
        ).strip()

    def _seconds(self, key: str, default: float) -> float:
        return float(self.settings.get(key, default))

    @property
    def maximum_storage_bytes(self) -> int:
        return int(self.settings.get("maximum_storage_mb", 4096)) * 1024 * 1024

    @property
    def minimum_free_bytes(self) -> int:
        return int(self.settings.get("minimum_free_space_mb", 2048)) * 1024 * 1024

    @property
    def unavailable_path(self) -> Path:
        return self.config.system.audio_dir / "stories-unavailable.ulaw"

    @property
    def outro_path(self) -> Path:
        return self.audio_dir / "outro.ulaw"

    @property
    def outro_profile_hash(self) -> str:
        profile = {
            "version": 1,
            "text": self.outro_text,
            "outro_pause_seconds": self._seconds("outro_pause_seconds", 0.8),
            "closing_pause_seconds": self._seconds("closing_pause_seconds", 0.6),
            "tts": {
                "provider": self.config.tts.provider,
                "voice": self.config.tts.voice,
                "rate": self.config.tts.rate,
                "length_scale": self.config.tts.length_scale,
            },
        }
        encoded = json.dumps(profile, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    def _validate_settings(self) -> None:
        if not isinstance(self.settings.get("enabled", False), bool):
            raise ConfigurationError("services.stories.enabled must be true or false")
        if str(self.settings.get("provider", "librivox")).casefold() != "librivox":
            raise ConfigurationError("services.stories.provider must be librivox")
        if not isinstance(self.settings.get("keep_source_audio", False), bool):
            raise ConfigurationError("services.stories.keep_source_audio must be true or false")
        for key, default, minimum, maximum in (
            ("minimum_duration_seconds", 180, 30, 7200),
            ("maximum_duration_seconds", 1200, 60, 14400),
            ("recent_exclusion_count", 20, 0, 500),
            ("import_limit", 25, 1, 500),
            ("maximum_library_items", 250, 1, 5000),
            ("maximum_source_file_mb", 32, 1, 1024),
            ("maximum_storage_mb", 4096, 128, 102400),
            ("minimum_free_space_mb", 2048, 128, 102400),
        ):
            try:
                value = int(self.settings.get(key, default))
            except (TypeError, ValueError) as exc:
                raise ConfigurationError(f"services.stories.{key} must be an integer") from exc
            if not minimum <= value <= maximum:
                raise ConfigurationError(
                    f"services.stories.{key} must be between {minimum} and {maximum}"
                )
        if int(self.settings.get("minimum_duration_seconds", 180)) > int(
            self.settings.get("maximum_duration_seconds", 1200)
        ):
            raise ConfigurationError("Story minimum duration cannot exceed maximum duration")
        for key in ("collection_ids", "title_blacklist", "author_blacklist"):
            value = self.settings.get(key, [])
            if not isinstance(value, list) or not all(
                isinstance(item, (str, int)) for item in value
            ):
                raise ConfigurationError(f"services.stories.{key} must be a list")
        outro = self.settings.get(
            "outro_text", "Thanks for calling Party Wire. Goodbye."
        )
        if not isinstance(outro, str):
            raise ConfigurationError("services.stories.outro_text must be text")
        if len(outro) > 200:
            raise ConfigurationError(
                "services.stories.outro_text cannot exceed 200 characters"
            )
        for key, default in (
            ("outro_pause_seconds", 0.8),
            ("closing_pause_seconds", 0.6),
        ):
            try:
                value = float(self.settings.get(key, default))
            except (TypeError, ValueError) as exc:
                raise ConfigurationError(
                    f"services.stories.{key} must be numeric"
                ) from exc
            if not 0 <= value <= 10:
                raise ConfigurationError(
                    f"services.stories.{key} must be between 0 and 10 seconds"
                )

    def _require_enabled(self) -> None:
        if not self.enabled:
            raise ServiceUnavailableError("Service 'stories' is disabled")

    def storage_stats(self) -> StoryStorageStats:
        source_bytes = _tree_size(self.source_dir)
        telephone_bytes = _tree_size(self.audio_dir)
        anchor = self.audio_dir if self.audio_dir.exists() else self.config.system.audio_dir
        anchor.mkdir(parents=True, exist_ok=True)
        disk_free = shutil.disk_usage(anchor).free
        return StoryStorageStats(
            source_bytes=source_bytes,
            telephone_bytes=telephone_bytes,
            library_bytes=source_bytes + telephone_bytes,
            limit_bytes=self.maximum_storage_bytes,
            disk_free_bytes=disk_free,
            minimum_free_bytes=self.minimum_free_bytes,
        )

    def _check_storage(self, *, source_bytes: int, duration_seconds: int) -> None:
        stats = self.storage_stats()
        output_bytes = duration_seconds * TELEPHONE_BYTES_PER_SECOND
        retained = output_bytes + INTRO_ESTIMATE_BYTES
        if self.keep_source_audio:
            retained += source_bytes
        if stats.library_bytes + retained > stats.limit_bytes:
            raise StorageLimitError(
                f"story would exceed the {format_bytes(stats.limit_bytes)} library limit"
            )
        # FFmpeg writes 48 kHz mono 16-bit PCM, and SoX peak normalization may
        # need another PCM-sized temporary pass in addition to the final ulaw.
        pcm_work_bytes = duration_seconds * DECODED_PCM_BYTES_PER_SECOND * 2
        temporary_peak = (
            source_bytes + pcm_work_bytes + output_bytes + INTRO_ESTIMATE_BYTES
        )
        if stats.disk_free_bytes - temporary_peak < stats.minimum_free_bytes:
            raise StorageLimitError(
                f"story would reduce free disk below {format_bytes(stats.minimum_free_bytes)}"
            )

    def _accepted(self, candidate: StoryCandidate) -> bool:
        minimum = int(self.settings.get("minimum_duration_seconds", 180))
        maximum = int(self.settings.get("maximum_duration_seconds", 1200))
        if not minimum <= candidate.duration_seconds <= maximum:
            return False
        if candidate.language.casefold() not in {"english", "en", "en-us", "en-gb"}:
            return False
        title = candidate.title.casefold()
        author = (candidate.author or "").casefold()
        title_blacklist = [
            str(value).casefold()
            for value in self.settings.get("title_blacklist", [])
        ]
        author_blacklist = [
            str(value).casefold()
            for value in self.settings.get("author_blacklist", [])
        ]
        return not any(term in title for term in title_blacklist) and not any(
            term in author for term in author_blacklist
        )

    def _download(self, candidate: StoryCandidate, destination: Path) -> tuple[Path, int]:
        response = self.session.get(
            candidate.audio_source_url,
            headers={"User-Agent": f"PartyWire/{__version__}"},
            timeout=(5, 60),
            stream=True,
        )
        maximum = int(self.settings.get("maximum_source_file_mb", 32)) * 1024 * 1024
        try:
            response.raise_for_status()
            final_url = str(getattr(response, "url", candidate.audio_source_url))
            if urlparse(final_url).scheme != "https":
                raise ValueError("source audio redirected away from HTTPS")
            content_type = response.headers.get("Content-Type", "").partition(";")[0].strip()
            if content_type and not (
                content_type.startswith("audio/")
                or content_type == "application/octet-stream"
            ):
                raise ValueError(f"source response is not audio ({content_type})")
            length_header = response.headers.get("Content-Length")
            declared = int(length_header) if length_header else 0
            if declared > maximum:
                raise ValueError("source audio exceeds maximum_source_file_mb")
            # Reserve for the configured maximum before writing. A missing or
            # dishonest Content-Length must not consume the OS free-space reserve.
            self._check_storage(
                source_bytes=maximum, duration_seconds=candidate.duration_seconds
            )
            total = 0
            with destination.open("xb") as handle:
                for chunk in response.iter_content(chunk_size=64 * 1024):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > maximum:
                        raise ValueError("source audio exceeds maximum_source_file_mb")
                    handle.write(chunk)
            if total < 1024:
                raise ValueError("downloaded source audio is unexpectedly small")
            self._check_storage(source_bytes=total, duration_seconds=candidate.duration_seconds)
            return destination, total
        except Exception:
            destination.unlink(missing_ok=True)
            raise
        finally:
            response.close()

    @staticmethod
    def intro_text(candidate: StoryCandidate) -> str:
        if candidate.author and candidate.author.casefold() not in {"various", "unknown"}:
            return f"Today's story is {candidate.title}, by {candidate.author}."
        return f"Today's story is {candidate.title}."

    def _import(self, item: ContentItem, candidate: StoryCandidate) -> None:
        self.source_dir.mkdir(parents=True, exist_ok=True)
        self.audio_dir.mkdir(parents=True, exist_ok=True)
        self.intro_dir.mkdir(parents=True, exist_ok=True)
        suffix = Path(urlparse(candidate.audio_source_url).path).suffix.lower()
        if suffix not in {".mp3", ".ogg", ".m4a", ".wav"}:
            suffix = ".media"
        source_name = f"{item.id:06d}{suffix}"
        audio_name = f"{item.id:06d}.ulaw"
        intro_name = f"intros/{item.id:06d}.ulaw"
        destination = self.audio_dir / audio_name
        intro_destination = self.audio_dir / intro_name
        with tempfile.TemporaryDirectory(prefix=".import-", dir=self.source_dir) as workspace:
            work = Path(workspace)
            downloaded, _ = self._download(candidate, work / source_name)
            converted = work / audio_name
            self.converter.convert_long_form(downloaded, converted)
            expected = candidate.duration_seconds * TELEPHONE_BYTES_PER_SECOND
            actual = converted.stat().st_size if converted.is_file() else 0
            if not (
                expected * MINIMUM_AUDIO_DURATION_RATIO
                <= actual
                <= expected * MAXIMUM_AUDIO_DURATION_RATIO
            ):
                raise RuntimeError(
                    "story conversion duration mismatch: "
                    f"expected about {format_bytes(expected)}, got {format_bytes(actual)}"
                )
            atomic_publish(converted, destination)
            source_filename: str | None = None
            if self.keep_source_audio:
                source_destination = self.source_dir / source_name
                atomic_publish(downloaded, source_destination)
                source_filename = source_name
        intro_filename: str | None = None
        if self.publisher is not None:
            try:
                self.publisher.publish(self.intro_text(candidate), intro_destination)
                intro_filename = intro_name
            except Exception:
                self.logger.exception("Could not generate intro for story %06d", item.id)
        audio_digest = hashlib.sha256()
        with destination.open("rb") as handle:
            for chunk in iter(lambda: handle.read(64 * 1024), b""):
                audio_digest.update(chunk)
        digest = audio_digest.hexdigest()
        self.library.set_story_media(
            self.name,
            item.id,
            audio_filename=audio_name,
            intro_filename=intro_filename,
            source_filename=source_filename,
            audio_hash=digest,
        )

    def ensure_runtime(self) -> None:
        self.library.initialize()
        if self.publisher is None:
            return
        if not (
            self.unavailable_path.is_file()
            and self.unavailable_path.stat().st_size > 0
        ):
            self.publisher.publish(self.failure_text, self.unavailable_path)
        if not self.outro_text:
            return
        profile_hash = self.outro_profile_hash
        if (
            self.outro_path.is_file()
            and self.outro_path.stat().st_size > 0
            and self.library.get_state(self.name, "outro_profile_hash")
            == profile_hash
        ):
            return
        self.publisher.publish_sequence(
            [self.outro_text],
            self.outro_path,
            pauses_seconds=[],
            leading_silence_seconds=self._seconds("outro_pause_seconds", 0.8),
            trailing_silence_seconds=self._seconds("closing_pause_seconds", 0.6),
        )
        self.library.set_state(self.name, "outro_profile_hash", profile_hash)

    def refresh(self) -> StoryRefreshResult:
        self._require_enabled()
        self.ensure_runtime()
        try:
            candidates = self.provider.discover(self.settings)
        except Exception:
            self.logger.exception("Story discovery failed; keeping the existing library")
            return StoryRefreshResult(success=False)
        accepted = rejected = duplicates = imported = failures = storage_skips = 0
        limit = int(self.settings.get("import_limit", 25))
        maximum_items = int(self.settings.get("maximum_library_items", 250))
        existing_total = self.library.stats(self.name).total
        for candidate in candidates:
            if not self._accepted(candidate):
                rejected += 1
                continue
            if existing_total >= maximum_items or imported >= limit:
                break
            item, inserted = self.library.add(
                service=self.name,
                source="librivox",
                source_id=candidate.source_id,
                setup=None,
                punchline=None,
                full_text=candidate.title,
                category=candidate.category,
                content_hash=candidate.content_hash,
                author=candidate.author,
                narrator=candidate.narrator,
                collection=candidate.collection,
                duration_seconds=candidate.duration_seconds,
                language=candidate.language,
                source_page_url=candidate.source_page_url,
                audio_source_url=candidate.audio_source_url,
            )
            if not inserted:
                duplicates += 1
                if item.audio_filename and valid_story_audio(
                    item, self.audio_dir / item.audio_filename
                ):
                    continue
                # A prior interrupted/failed import leaves metadata for review,
                # but refresh must be able to repair it instead of treating it
                # as a permanently complete duplicate.
                try:
                    self._import(item, candidate)
                    self.library.set_enabled(self.name, item.id, True)
                    imported += 1
                except StorageLimitError as exc:
                    storage_skips += 1
                    self.logger.warning("Storage limit stopped story import: %s", exc)
                    break
                except Exception:
                    failures += 1
                    self.logger.exception("Could not repair story %s", candidate.title)
                continue
            accepted += 1
            existing_total += 1
            try:
                self._import(item, candidate)
                imported += 1
            except StorageLimitError as exc:
                storage_skips += 1
                self.library.set_enabled(self.name, item.id, False)
                self.logger.warning("Storage limit stopped story import: %s", exc)
                break
            except Exception:
                failures += 1
                self.library.set_enabled(self.name, item.id, False)
                self.logger.exception("Could not import story %s", candidate.title)
        self.library.set_state(self.name, "last_refresh_at", str(time.time()))
        return StoryRefreshResult(
            success=failures == 0 and storage_skips == 0,
            discovered=len(candidates),
            accepted=accepted,
            rejected=rejected,
            duplicates=duplicates,
            imported=imported,
            failures=failures,
            storage_skips=storage_skips,
        )

    def select(self, *, record_play: bool = True) -> ContentItem:
        self._require_enabled()
        self.library.initialize()
        item = self.library.select(
            self.name,
            recent_exclusion_count=int(self.settings.get("recent_exclusion_count", 20)),
            audio_root=self.audio_dir,
            record_play=record_play,
            audio_validator=valid_story_audio,
        )
        if item is None:
            raise ServiceUnavailableError("No enabled, playable stories are available")
        return item

    def playable_count(self) -> int:
        return sum(
            1
            for item in self.library.list_items(self.name, enabled_only=True)
            if item.audio_filename
            and valid_story_audio(item, self.audio_dir / item.audio_filename)
        )


def asterisk_story_paths(item: ContentItem) -> tuple[str, str]:
    if not item.audio_filename or not re.fullmatch(r"\d{6}\.ulaw", item.audio_filename):
        raise ValueError("Story has no canonical playback filename")
    intro = ""
    if item.intro_filename:
        if not re.fullmatch(r"intros/\d{6}\.ulaw", item.intro_filename):
            raise ValueError("Story has an unsafe intro filename")
        intro = f"partywire/stories/{Path(item.intro_filename).with_suffix('')}"
    return intro, f"partywire/stories/{Path(item.audio_filename).stem}"
