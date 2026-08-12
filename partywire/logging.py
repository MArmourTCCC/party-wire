"""Logging setup for CLI and systemd executions."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path


class _ServiceDefaultFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if not hasattr(record, "service"):
            record.service = "core"
        return True


def configure_logging(log_dir: Path, verbose: bool = False) -> logging.Logger:
    log_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("partywire")
    logger.setLevel(logging.DEBUG if verbose else logging.INFO)
    logger.handlers.clear()
    logger.propagate = False

    formatter = logging.Formatter(
        "%(asctime)s %(levelname)s [%(service)s] %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S%z",
    )
    service_filter = _ServiceDefaultFilter()

    file_handler = RotatingFileHandler(
        log_dir / "partywire.log",
        maxBytes=1_000_000,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    file_handler.addFilter(service_filter)
    logger.addHandler(file_handler)

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    console_handler.addFilter(service_filter)
    logger.addHandler(console_handler)
    return logger


def service_logger(logger: logging.Logger, service_name: str) -> logging.LoggerAdapter:
    return logging.LoggerAdapter(logger, {"service": service_name})
