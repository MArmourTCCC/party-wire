"""Common interface and execution behavior for Party Wire services."""

from __future__ import annotations

import logging
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

from partywire.audio import AudioPublisher
from partywire.config import PartyWireConfig


class ServiceUnavailableError(RuntimeError):
    """Raised when a service cannot produce current or fallback content."""


@dataclass(frozen=True)
class ServiceResult:
    text: str | None
    audio_path: Path | None
    success: bool
    used_failure_announcement: bool = False
    preserved_existing_audio: bool = False


class Service(ABC):
    name: str
    output_filename: str
    failure_text = "This Party Wire service is temporarily unavailable. Please try again later."

    def __init__(
        self,
        config: PartyWireConfig,
        publisher: AudioPublisher | None,
        logger: logging.Logger,
    ) -> None:
        self.config = config
        self.settings = config.service(self.name)
        self.publisher = publisher
        self.logger = logger

    @property
    def enabled(self) -> bool:
        return bool(self.settings.get("enabled", False))

    @property
    def output_path(self) -> Path:
        return self.config.system.audio_dir / self.output_filename

    @abstractmethod
    def generate_text(self, *, force: bool = False) -> str:
        """Return concise text suitable for a telephone announcement."""

    def run(self, *, force: bool = False, text_only: bool = False) -> ServiceResult:
        if not self.enabled:
            raise ServiceUnavailableError(f"Service '{self.name}' is disabled")
        started = time.monotonic()
        try:
            unavailable = False
            try:
                text = self.generate_text(force=force)
            except ServiceUnavailableError:
                unavailable = True
                self.logger.exception("No live or cached service data is available")
                text = self.failure_text

            if text_only:
                return ServiceResult(text=text, audio_path=None, success=not unavailable)

            if unavailable and self.output_path.exists():
                self.logger.warning("Preserving previous known-good audio at %s", self.output_path)
                return ServiceResult(
                    text=None,
                    audio_path=self.output_path,
                    success=False,
                    preserved_existing_audio=True,
                )
            if self.publisher is None:
                raise RuntimeError("Audio publisher is required unless --text-only is used")

            self.publisher.publish(text, self.output_path)
            return ServiceResult(
                text=text,
                audio_path=self.output_path,
                success=not unavailable,
                used_failure_announcement=unavailable,
            )
        finally:
            self.logger.info("Service execution finished in %.2f seconds", time.monotonic() - started)
