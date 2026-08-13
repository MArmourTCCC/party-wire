"""Dial-a-Joke content import, filtering, audio generation, and selection."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import requests

from partywire import __version__
from partywire.audio import AudioPublisher
from partywire.config import ConfigurationError, PartyWireConfig
from partywire.content import ContentItem, ContentLibrary
from partywire.service import ServiceUnavailableError


JOKEAPI_URL = "https://v2.jokeapi.dev/joke/Misc,Pun,Christmas"
MAX_RESPONSE_BYTES = 1_000_000
PROVIDER_BATCH_SIZE = 10
MAX_REFRESH_REQUESTS = 20
AUDIO_PROFILE_VERSION = 2

# JokeAPI's safe mode and blacklist flags are the first layer. These small,
# intentionally conservative lists are the local, auditable second layer.
REJECTED_CATEGORIES = {"dark", "political", "religious", "spooky"}
ALLOWED_CATEGORIES = {"misc", "pun", "christmas"}
PROHIBITED_TERMS = {
    "alcohol",
    "asian",
    "ass",
    "beer",
    "bitch",
    "black",
    "blind",
    "boyfriend",
    "crime",
    "cocaine",
    "dating",
    "dead",
    "deaf",
    "death",
    "democrat",
    "disabled",
    "divorce",
    "drunk",
    "exorcist",
    "fuck",
    "gay",
    "girlfriend",
    "gun",
    "husband",
    "jew",
    "kill",
    "killed",
    "knife",
    "lesbian",
    "marijuana",
    "murder",
    "murdered",
    "muslim",
    "naked",
    "porn",
    "prick",
    "pricks",
    "republican",
    "sex",
    "shoot",
    "shot",
    "shit",
    "slut",
    "weapon",
    "vodka",
    "wife",
    "wine",
    "white",
}
PROHIBITED_PHRASES = {
    "adult film",
    "dad, come back",
    "drug dealer",
    "energy drink",
    "ex axis",
    "go to hell",
    "laced them",
    "one night stand",
    "past relationship",
    "red bull",
    "relationship status",
    "sexual relationship",
    "trickle down",
    "walked into a bar",
    "walks into a bar",
}
_PUNCTUATION_TRANSLATION = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2013": "-",
        "\u2014": "-",
        "\u2026": "...",
    }
)


def normalize_joke_text(value: Any) -> str:
    """Normalize display text so formatting variations deduplicate consistently."""
    if not isinstance(value, str):
        return ""
    text = unicodedata.normalize("NFKC", value).translate(_PUNCTUATION_TRANSLATION)
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"\s+([,.;:!?])", r"\1", text)
    return text


def joke_content_hash(setup: str | None, punchline: str | None, full_text: str) -> str:
    # Full text already contains setup and punchline. Hashing only this normalized
    # representation also catches a provider changing an item from one-line to two-part.
    canonical = full_text.casefold()
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def is_kid_safe(
    text: str, *, category: str | None = None, flags: dict[str, Any] | None = None
) -> bool:
    """Apply conservative local checks; this reduces risk but is not a guarantee."""
    if category and category.casefold() in REJECTED_CATEGORIES:
        return False
    if not category or category.casefold() not in ALLOWED_CATEGORIES:
        return False
    if flags and any(bool(value) for value in flags.values()):
        return False
    folded = text.casefold()
    if any(phrase in folded for phrase in PROHIBITED_PHRASES):
        return False
    words = set(re.findall(r"[a-z]+", folded))
    prohibited_roots = (
        "assault",
        "explod",
        "relationship",
    )
    if any(word.startswith(prohibited_roots) for word in words):
        return False
    return not bool(words & PROHIBITED_TERMS)


@dataclass(frozen=True)
class JokeCandidate:
    source_id: str | None
    setup: str | None
    punchline: str | None
    full_text: str
    category: str | None
    content_hash: str

    @property
    def spoken_text(self) -> str:
        if self.setup and self.punchline:
            return f"{self.setup}\n\n{self.punchline}"
        return self.full_text


def candidate_from_payload(payload: Any) -> JokeCandidate | None:
    if not isinstance(payload, dict):
        return None
    category = normalize_joke_text(payload.get("category")) or None
    flags = payload.get("flags")
    if not isinstance(flags, dict):
        return None
    joke_type = payload.get("type")
    setup: str | None = None
    punchline: str | None = None
    if joke_type == "twopart":
        setup = normalize_joke_text(payload.get("setup"))
        punchline = normalize_joke_text(payload.get("delivery"))
        if not setup or not punchline:
            return None
        full_text = f"{setup} {punchline}"
    elif joke_type == "single":
        full_text = normalize_joke_text(payload.get("joke"))
        if not full_text:
            return None
    else:
        return None
    if len(full_text) > 500 or not is_kid_safe(
        full_text, category=category, flags=flags
    ):
        return None
    source_id = payload.get("id")
    return JokeCandidate(
        source_id=str(source_id) if source_id is not None else None,
        setup=setup,
        punchline=punchline,
        full_text=full_text,
        category=category,
        content_hash=joke_content_hash(setup, punchline, full_text),
    )


def format_joke(item: ContentItem) -> str:
    if item.setup and item.punchline:
        return f"{item.setup}\n\n{item.punchline}"
    return item.full_text


def asterisk_playback_path(item: ContentItem) -> str:
    if not item.audio_filename:
        raise ValueError("Joke has no generated audio")
    filename = Path(item.audio_filename)
    if filename.is_absolute() or filename.parent != Path(".") or filename.suffix != ".ulaw":
        raise ValueError("Joke has an unsafe audio filename")
    if not re.fullmatch(r"\d{6}\.ulaw", filename.name):
        raise ValueError("Joke audio filename is not canonical")
    return f"partywire/jokes/{filename.stem}"


class JokeProvider(Protocol):
    def fetch_batch(self, *, amount: int = PROVIDER_BATCH_SIZE) -> list[dict[str, Any]]: ...


class JokeAPIClient:
    """Fetch provider-filtered candidates from JokeAPI during refresh only."""

    def __init__(self, session: requests.Session | None = None) -> None:
        self.session = session or requests.Session()

    def fetch_batch(self, *, amount: int = PROVIDER_BATCH_SIZE) -> list[dict[str, Any]]:
        params = {
            "amount": max(1, min(PROVIDER_BATCH_SIZE, amount)),
            "lang": "en",
            "safe-mode": "",
            "blacklistFlags": "nsfw,religious,political,racist,sexist,explicit",
        }
        response = self.session.get(
            JOKEAPI_URL,
            params=params,
            headers={
                "User-Agent": f"PartyWire/{__version__} (+local family telephone service)"
            },
            timeout=(3.05, 10),
            stream=True,
        )
        try:
            response.raise_for_status()
            content_length = response.headers.get("Content-Length")
            if content_length and int(content_length) > MAX_RESPONSE_BYTES:
                raise ValueError("JokeAPI response exceeds size limit")
            chunks: list[bytes] = []
            total = 0
            for chunk in response.iter_content(chunk_size=16_384):
                total += len(chunk)
                if total > MAX_RESPONSE_BYTES:
                    raise ValueError("JokeAPI response exceeds size limit")
                chunks.append(chunk)
            data = json.loads(b"".join(chunks))
        finally:
            response.close()
        if not isinstance(data, dict) or data.get("error") is not False:
            message = (
                data.get("message", "invalid response")
                if isinstance(data, dict)
                else "invalid response"
            )
            raise ValueError(f"JokeAPI request failed: {message}")
        records = data.get("jokes")
        if records is None:
            records = [data]
        if not isinstance(records, list):
            raise ValueError("JokeAPI response does not contain a joke list")
        return [record for record in records if isinstance(record, dict)]


@dataclass(frozen=True)
class MaintenanceResult:
    success: bool
    fetched: int = 0
    accepted: int = 0
    rejected: int = 0
    duplicates: int = 0
    generated: int = 0
    generation_failures: int = 0
    disabled_by_audit: int = 0


class JokesService:
    name = "jokes"
    failure_text = (
        "The Party Wire Dial-a-Joke service is temporarily unavailable. "
        "Please try again later."
    )

    def __init__(
        self,
        config: PartyWireConfig,
        publisher: AudioPublisher | None,
        logger: logging.Logger,
        *,
        provider: JokeProvider | None = None,
        library: ContentLibrary | None = None,
    ) -> None:
        self.config = config
        self.settings = config.service(self.name)
        self.publisher = publisher
        self.logger = logger
        self.provider = provider or JokeAPIClient()
        self.library_dir = config.system.temp_dir / "jokes"
        self.library = library or ContentLibrary(self.library_dir / "library.sqlite3")
        self.audio_dir = config.system.audio_dir / "jokes"
        self._validate_settings()

    @property
    def enabled(self) -> bool:
        return bool(self.settings.get("enabled", False))

    @property
    def minimum_library_size(self) -> int:
        return int(self.settings.get("minimum_library_size", 50))

    @property
    def recent_exclusion_count(self) -> int:
        return int(self.settings.get("recent_exclusion_count", 10))

    @property
    def intro_text(self) -> str:
        return str(self.settings.get("intro_text", "Here's your joke.")).strip()

    @property
    def outro_text(self) -> str:
        return str(
            self.settings.get("outro_text", "Thanks for calling Party Wire.")
        ).strip()

    def _seconds(self, key: str, default: float) -> float:
        return float(self.settings.get(key, default))

    @property
    def render_profile_hash(self) -> str:
        profile = {
            "version": AUDIO_PROFILE_VERSION,
            "intro_text": self.intro_text,
            "outro_text": self.outro_text,
            "lead_in_seconds": self._seconds("lead_in_seconds", 0.4),
            "intro_pause_seconds": self._seconds("intro_pause_seconds", 0.7),
            "punchline_pause_seconds": self._seconds(
                "punchline_pause_seconds", 1.5
            ),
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

    def _prompt_cache_path(self, text: str) -> Path:
        profile = {
            "version": 1,
            "text": text,
            "tts": {
                "provider": self.config.tts.provider,
                "voice": self.config.tts.voice,
                "rate": self.config.tts.rate,
                "length_scale": self.config.tts.length_scale,
            },
        }
        encoded = json.dumps(profile, sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        return self.library_dir / "prompt-audio" / f"{digest}.wav"

    @property
    def unavailable_path(self) -> Path:
        return self.config.system.audio_dir / "jokes-unavailable.ulaw"

    def _validate_settings(self) -> None:
        if not isinstance(self.settings.get("enabled", False), bool):
            raise ConfigurationError("services.jokes.enabled must be true or false")
        if str(self.settings.get("provider", "jokeapi")).casefold() != "jokeapi":
            raise ConfigurationError("services.jokes.provider must be jokeapi")
        for key, default, minimum, maximum in (
            ("minimum_library_size", 50, 1, 500),
            ("recent_exclusion_count", 10, 0, 100),
        ):
            try:
                value = int(self.settings.get(key, default))
            except (TypeError, ValueError) as exc:
                raise ConfigurationError(f"services.jokes.{key} must be an integer") from exc
            if not minimum <= value <= maximum:
                raise ConfigurationError(
                    f"services.jokes.{key} must be between {minimum} and {maximum}"
                )
        for key, default in (
            ("lead_in_seconds", 0.4),
            ("intro_pause_seconds", 0.7),
            ("punchline_pause_seconds", 1.5),
            ("outro_pause_seconds", 0.8),
            ("closing_pause_seconds", 0.6),
        ):
            try:
                value = float(self.settings.get(key, default))
            except (TypeError, ValueError) as exc:
                raise ConfigurationError(
                    f"services.jokes.{key} must be numeric"
                ) from exc
            if not 0 <= value <= 10:
                raise ConfigurationError(
                    f"services.jokes.{key} must be between 0 and 10 seconds"
                )
        for key, default in (
            ("intro_text", "Here's your joke."),
            ("outro_text", "Thanks for calling Party Wire."),
        ):
            value = self.settings.get(key, default)
            if not isinstance(value, str):
                raise ConfigurationError(f"services.jokes.{key} must be text")
            if len(value) > 200:
                raise ConfigurationError(
                    f"services.jokes.{key} cannot exceed 200 characters"
                )

    def _require_enabled(self) -> None:
        if not self.enabled:
            raise ServiceUnavailableError("Service 'jokes' is disabled")

    def _ensure_unavailable_audio(self) -> int:
        if self.unavailable_path.is_file() and self.unavailable_path.stat().st_size > 0:
            return 0
        if self.publisher is None:
            return 1
        try:
            self.publisher.publish(self.failure_text, self.unavailable_path)
            return 0
        except Exception:
            self.logger.exception("Could not generate Dial-a-Joke unavailable prompt")
            return 1

    def _audit_existing_library(self) -> int:
        unsafe_ids = [
            item.id
            for item in self.library.list_items(self.name, enabled_only=True)
            if not is_kid_safe(item.full_text, category=item.category)
        ]
        disabled = self.library.disable_items(self.name, unsafe_ids)
        if disabled:
            self.logger.warning(
                "Disabled %d existing joke(s) rejected by the current safety policy",
                disabled,
            )
        return disabled

    def _audio_sequence(
        self, item: ContentItem
    ) -> tuple[list[str], list[float]]:
        texts: list[str] = []
        pauses: list[float] = []

        def append(text: str, pause_before: float | None = None) -> None:
            if not text:
                return
            if texts:
                pauses.append(0 if pause_before is None else pause_before)
            texts.append(text)

        append(self.intro_text)
        if item.setup and item.punchline:
            append(
                item.setup,
                self._seconds("intro_pause_seconds", 0.7)
                if self.intro_text
                else None,
            )
            append(
                item.punchline,
                self._seconds("punchline_pause_seconds", 1.5),
            )
        else:
            append(
                item.full_text,
                self._seconds("intro_pause_seconds", 0.7)
                if self.intro_text
                else None,
            )
        append(
            self.outro_text,
            self._seconds("outro_pause_seconds", 0.8),
        )
        return texts, pauses

    def _prepare_shared_speech(self) -> dict[str, Path]:
        if self.publisher is None:
            return {}
        prepared: dict[str, Path] = {}
        paths_by_text: dict[str, Path] = {}
        for label, text in (("intro", self.intro_text), ("outro", self.outro_text)):
            if not text:
                continue
            path = paths_by_text.get(text)
            if path is None:
                path = self.publisher.prepare_speech(
                    text,
                    self._prompt_cache_path(text),
                    label=label,
                )
                paths_by_text[text] = path
            prepared[label] = path
        return prepared

    def _prepared_indexes(
        self, texts: list[str], shared_speech: dict[str, Path]
    ) -> dict[int, Path]:
        prepared: dict[int, Path] = {}
        if self.intro_text and "intro" in shared_speech:
            prepared[0] = shared_speech["intro"]
        if self.outro_text and "outro" in shared_speech:
            prepared[len(texts) - 1] = shared_speech["outro"]
        return prepared

    def _generate_missing_audio(self) -> tuple[int, int]:
        if self.publisher is None:
            return 0, 0
        generated = 0
        failures = 0
        self.audio_dir.mkdir(parents=True, exist_ok=True)
        audio_hash = self.render_profile_hash
        items = list(
            self.library.audio_items_needing_generation(
                self.name,
                self.audio_dir,
                expected_audio_hash=audio_hash,
            )
        )
        if not items:
            return 0, 0
        try:
            shared_speech = self._prepare_shared_speech()
        except Exception:
            self.logger.exception(
                "Could not prepare reusable Dial-a-Joke intro/outro speech"
            )
            return 0, 1
        for item in items:
            filename = f"{item.id:06d}.ulaw"
            destination = self.audio_dir / filename
            try:
                texts, pauses = self._audio_sequence(item)
                self.publisher.publish_sequence(
                    texts,
                    destination,
                    pauses_seconds=pauses,
                    leading_silence_seconds=self._seconds(
                        "lead_in_seconds", 0.4
                    ),
                    trailing_silence_seconds=self._seconds(
                        "closing_pause_seconds", 0.6
                    ),
                    prepared_segments=self._prepared_indexes(
                        texts, shared_speech
                    ),
                )
                self.library.set_audio_filename(
                    self.name,
                    item.id,
                    filename,
                    audio_hash=audio_hash,
                )
                generated += 1
            except Exception:
                failures += 1
                self.logger.exception("Audio generation failed for joke %06d", item.id)
        return generated, failures

    def maintain(self) -> MaintenanceResult:
        self._require_enabled()
        self.library.initialize()
        self.library.set_state(
            self.name, "recent_exclusion_count", str(self.recent_exclusion_count)
        )
        disabled = self._audit_existing_library()
        prompt_failures = self._ensure_unavailable_audio()
        generated, failures = self._generate_missing_audio()
        failures += prompt_failures
        self.logger.info(
            "Joke maintenance: generated=%d generation_failures=%d disabled_by_audit=%d",
            generated,
            failures,
            disabled,
        )
        return MaintenanceResult(
            success=failures == 0,
            generated=generated,
            generation_failures=failures,
            disabled_by_audit=disabled,
        )

    def refresh(self) -> MaintenanceResult:
        self._require_enabled()
        self.library.initialize()
        self.library.set_state(
            self.name, "recent_exclusion_count", str(self.recent_exclusion_count)
        )
        disabled = self._audit_existing_library()
        stats = self.library.stats(self.name)
        desired_new = max(10, self.minimum_library_size - stats.enabled)
        requests_needed = max(1, math.ceil(desired_new / PROVIDER_BATCH_SIZE))
        request_limit = min(MAX_REFRESH_REQUESTS, max(requests_needed * 3, 3))
        fetched = accepted = rejected = duplicates = 0
        provider_failed = False

        for _ in range(request_limit):
            if accepted >= desired_new:
                break
            try:
                records = self.provider.fetch_batch(amount=PROVIDER_BATCH_SIZE)
            except Exception as exc:
                provider_failed = True
                self.logger.error("JokeAPI refresh failed; preserving local library: %s", exc)
                break
            fetched += len(records)
            for payload in records:
                candidate = candidate_from_payload(payload)
                if candidate is None:
                    rejected += 1
                    continue
                _, inserted = self.library.add(
                    service=self.name,
                    source="jokeapi",
                    source_id=candidate.source_id,
                    setup=candidate.setup,
                    punchline=candidate.punchline,
                    full_text=candidate.full_text,
                    category=candidate.category,
                    content_hash=candidate.content_hash,
                )
                if inserted:
                    accepted += 1
                else:
                    duplicates += 1

        if fetched:
            self.library.set_state(self.name, "last_refresh_at", str(time.time()))
        enabled_after_import = self.library.stats(self.name).enabled
        if enabled_after_import < self.minimum_library_size:
            self.logger.warning(
                "Joke library remains below its configured minimum: %d of %d",
                enabled_after_import,
                self.minimum_library_size,
            )
        prompt_failures = self._ensure_unavailable_audio()
        generated, generation_failures = self._generate_missing_audio()
        generation_failures += prompt_failures
        self.logger.info(
            "Joke refresh: fetched=%d accepted=%d rejected=%d duplicates=%d "
            "generated=%d generation_failures=%d disabled_by_audit=%d",
            fetched,
            accepted,
            rejected,
            duplicates,
            generated,
            generation_failures,
            disabled,
        )
        return MaintenanceResult(
            success=not provider_failed and generation_failures == 0,
            fetched=fetched,
            accepted=accepted,
            rejected=rejected,
            duplicates=duplicates,
            generated=generated,
            generation_failures=generation_failures,
            disabled_by_audit=disabled,
        )

    def preview(self) -> ContentItem:
        self._require_enabled()
        selected = self.library.select(
            self.name,
            recent_exclusion_count=self.recent_exclusion_count,
            record_play=False,
        )
        if selected is None:
            raise ServiceUnavailableError(
                "The local joke library is empty; run 'partywire jokes --refresh' first"
            )
        return selected

    def select_for_call(self) -> ContentItem | None:
        if not self.enabled:
            return None
        return self.library.select(
            self.name,
            recent_exclusion_count=self.recent_exclusion_count,
            audio_root=self.audio_dir,
            record_play=True,
        )
