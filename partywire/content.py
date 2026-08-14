"""Small SQLite-backed content library shared by library-style services."""

from __future__ import annotations

import random
import sqlite3
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable, Iterable


@dataclass(frozen=True)
class ContentItem:
    id: int
    service: str
    source: str
    source_id: str | None
    setup: str | None
    punchline: str | None
    full_text: str
    category: str | None
    enabled: bool
    audio_filename: str | None
    content_hash: str
    audio_hash: str | None
    created_at: float
    updated_at: float
    last_played_at: float | None
    play_count: int
    author: str | None = None
    narrator: str | None = None
    collection: str | None = None
    duration_seconds: int | None = None
    language: str | None = None
    source_page_url: str | None = None
    audio_source_url: str | None = None
    source_filename: str | None = None
    intro_filename: str | None = None


@dataclass(frozen=True)
class LibraryStats:
    total: int
    enabled: int
    audio_ready: int
    last_refresh_at: float | None
    last_played_at: float | None = None


class ContentLibrary:
    """Store content and playback history without requiring a database server."""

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
                CREATE TABLE IF NOT EXISTS content_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    service TEXT NOT NULL,
                    source TEXT NOT NULL,
                    source_id TEXT,
                    setup TEXT,
                    punchline TEXT,
                    full_text TEXT NOT NULL,
                    category TEXT,
                    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
                    audio_filename TEXT,
                    content_hash TEXT NOT NULL,
                    audio_hash TEXT,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    last_played_at REAL,
                    play_count INTEGER NOT NULL DEFAULT 0,
                    author TEXT,
                    narrator TEXT,
                    collection_name TEXT,
                    duration_seconds INTEGER,
                    language TEXT,
                    source_page_url TEXT,
                    audio_source_url TEXT,
                    source_filename TEXT,
                    intro_filename TEXT,
                    UNIQUE (service, content_hash)
                );
                CREATE INDEX IF NOT EXISTS content_items_select_idx
                    ON content_items(service, enabled, play_count);
                CREATE TABLE IF NOT EXISTS playback_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    service TEXT NOT NULL,
                    item_id INTEGER NOT NULL REFERENCES content_items(id) ON DELETE CASCADE,
                    played_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS playback_history_recent_idx
                    ON playback_history(service, id DESC);
                CREATE TABLE IF NOT EXISTS library_state (
                    service TEXT NOT NULL,
                    key TEXT NOT NULL,
                    value TEXT NOT NULL,
                    PRIMARY KEY (service, key)
                );
                """
            )
            columns = {
                str(row["name"])
                for row in connection.execute("PRAGMA table_info(content_items)")
            }
            migrations = {
                "audio_hash": "TEXT",
                "author": "TEXT",
                "narrator": "TEXT",
                "collection_name": "TEXT",
                "duration_seconds": "INTEGER",
                "language": "TEXT",
                "source_page_url": "TEXT",
                "audio_source_url": "TEXT",
                "source_filename": "TEXT",
                "intro_filename": "TEXT",
            }
            for name, sql_type in migrations.items():
                if name not in columns:
                    connection.execute(
                        f"ALTER TABLE content_items ADD COLUMN {name} {sql_type}"
                    )

    @staticmethod
    def _item(row: sqlite3.Row) -> ContentItem:
        def optional(name: str) -> object | None:
            return row[name] if name in row.keys() else None

        audio_hash_value = optional("audio_hash")
        return ContentItem(
            id=int(row["id"]),
            service=str(row["service"]),
            source=str(row["source"]),
            source_id=str(row["source_id"]) if row["source_id"] is not None else None,
            setup=str(row["setup"]) if row["setup"] is not None else None,
            punchline=str(row["punchline"]) if row["punchline"] is not None else None,
            full_text=str(row["full_text"]),
            category=str(row["category"]) if row["category"] is not None else None,
            enabled=bool(row["enabled"]),
            audio_filename=(
                str(row["audio_filename"]) if row["audio_filename"] is not None else None
            ),
            content_hash=str(row["content_hash"]),
            audio_hash=(
                str(audio_hash_value) if audio_hash_value is not None else None
            ),
            created_at=float(row["created_at"]),
            updated_at=float(row["updated_at"]),
            last_played_at=(
                float(row["last_played_at"]) if row["last_played_at"] is not None else None
            ),
            play_count=int(row["play_count"]),
            author=str(optional("author")) if optional("author") is not None else None,
            narrator=(
                str(optional("narrator")) if optional("narrator") is not None else None
            ),
            collection=(
                str(optional("collection_name"))
                if optional("collection_name") is not None
                else None
            ),
            duration_seconds=(
                int(optional("duration_seconds"))
                if optional("duration_seconds") is not None
                else None
            ),
            language=(
                str(optional("language")) if optional("language") is not None else None
            ),
            source_page_url=(
                str(optional("source_page_url"))
                if optional("source_page_url") is not None
                else None
            ),
            audio_source_url=(
                str(optional("audio_source_url"))
                if optional("audio_source_url") is not None
                else None
            ),
            source_filename=(
                str(optional("source_filename"))
                if optional("source_filename") is not None
                else None
            ),
            intro_filename=(
                str(optional("intro_filename"))
                if optional("intro_filename") is not None
                else None
            ),
        )

    def add(
        self,
        *,
        service: str,
        source: str,
        source_id: str | None,
        setup: str | None,
        punchline: str | None,
        full_text: str,
        category: str | None,
        content_hash: str,
        author: str | None = None,
        narrator: str | None = None,
        collection: str | None = None,
        duration_seconds: int | None = None,
        language: str | None = None,
        source_page_url: str | None = None,
        audio_source_url: str | None = None,
    ) -> tuple[ContentItem, bool]:
        """Insert one item, returning the existing item when its hash is a duplicate."""
        now = self.clock()
        with self._connect() as connection:
            cursor = connection.execute(
                """
                INSERT OR IGNORE INTO content_items
                    (service, source, source_id, setup, punchline, full_text, category,
                     content_hash, created_at, updated_at, author, narrator,
                     collection_name, duration_seconds, language, source_page_url,
                     audio_source_url)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    service,
                    source,
                    source_id,
                    setup,
                    punchline,
                    full_text,
                    category,
                    content_hash,
                    now,
                    now,
                    author,
                    narrator,
                    collection,
                    duration_seconds,
                    language,
                    source_page_url,
                    audio_source_url,
                ),
            )
            inserted = cursor.rowcount == 1
            row = connection.execute(
                "SELECT * FROM content_items WHERE service = ? AND content_hash = ?",
                (service, content_hash),
            ).fetchone()
        if row is None:  # pragma: no cover - defensive against external database damage
            raise RuntimeError("Content item disappeared after insertion")
        return self._item(row), inserted

    def list_items(self, service: str, *, enabled_only: bool = False) -> list[ContentItem]:
        if not self.path.exists():
            return []
        clause = " AND enabled = 1" if enabled_only else ""
        with self._connect(writable=False) as connection:
            rows = connection.execute(
                f"SELECT * FROM content_items WHERE service = ?{clause} ORDER BY id",  # noqa: S608
                (service,),
            ).fetchall()
        return [self._item(row) for row in rows]

    def set_enabled(self, service: str, item_id: int, enabled: bool) -> bool:
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE content_items SET enabled = ?, updated_at = ? "
                "WHERE service = ? AND id = ?",
                (int(enabled), self.clock(), service, item_id),
            )
        return cursor.rowcount == 1

    def set_audio_filename(
        self,
        service: str,
        item_id: int,
        filename: str,
        *,
        audio_hash: str | None = None,
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE content_items SET audio_filename = ?, audio_hash = ?, updated_at = ? "
                "WHERE service = ? AND id = ?",
                (filename, audio_hash, self.clock(), service, item_id),
            )

    def set_story_media(
        self,
        service: str,
        item_id: int,
        *,
        audio_filename: str,
        intro_filename: str | None,
        source_filename: str | None,
        audio_hash: str | None,
    ) -> None:
        """Publish all long-form media references in one database transaction."""
        with self._connect() as connection:
            connection.execute(
                "UPDATE content_items SET audio_filename = ?, intro_filename = ?, "
                "source_filename = ?, audio_hash = ?, updated_at = ? "
                "WHERE service = ? AND id = ?",
                (
                    audio_filename,
                    intro_filename,
                    source_filename,
                    audio_hash,
                    self.clock(),
                    service,
                    item_id,
                ),
            )

    def get_item(self, service: str, item_id: int) -> ContentItem | None:
        if not self.path.exists():
            return None
        with self._connect(writable=False) as connection:
            row = connection.execute(
                "SELECT * FROM content_items WHERE service = ? AND id = ?",
                (service, item_id),
            ).fetchone()
        return self._item(row) if row is not None else None

    def disable_items(self, service: str, item_ids: list[int]) -> int:
        if not item_ids:
            return 0
        placeholders = ",".join("?" for _ in item_ids)
        with self._connect() as connection:
            cursor = connection.execute(
                f"UPDATE content_items SET enabled = 0, updated_at = ? "  # noqa: S608
                f"WHERE service = ? AND enabled = 1 AND id IN ({placeholders})",
                (self.clock(), service, *item_ids),
            )
        return cursor.rowcount

    def set_state(self, service: str, key: str, value: str) -> None:
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO library_state(service, key, value) VALUES (?, ?, ?) "
                "ON CONFLICT(service, key) DO UPDATE SET value = excluded.value",
                (service, key, value),
            )

    def get_state(self, service: str, key: str) -> str | None:
        if not self.path.exists():
            return None
        with self._connect(writable=False) as connection:
            row = connection.execute(
                "SELECT value FROM library_state WHERE service = ? AND key = ?",
                (service, key),
            ).fetchone()
        return str(row["value"]) if row is not None else None

    def stats(self, service: str) -> LibraryStats:
        if not self.path.exists():
            return LibraryStats(0, 0, 0, None, None)
        try:
            with self._connect(writable=False) as connection:
                row = connection.execute(
                    """
                    SELECT COUNT(*) AS total,
                           SUM(CASE WHEN enabled = 1 THEN 1 ELSE 0 END) AS enabled,
                           SUM(CASE WHEN enabled = 1 AND audio_filename IS NOT NULL
                               THEN 1 ELSE 0 END)
                               AS audio_ready
                    FROM content_items WHERE service = ?
                    """,
                    (service,),
                ).fetchone()
                state = connection.execute(
                    "SELECT value FROM library_state WHERE service = ? AND key = 'last_refresh_at'",
                    (service,),
                ).fetchone()
                played = connection.execute(
                    "SELECT MAX(last_played_at) AS last_played_at "
                    "FROM content_items WHERE service = ?",
                    (service,),
                ).fetchone()
        except sqlite3.DatabaseError:
            return LibraryStats(0, 0, 0, None, None)
        return LibraryStats(
            total=int(row["total"] or 0),
            enabled=int(row["enabled"] or 0),
            audio_ready=int(row["audio_ready"] or 0),
            last_refresh_at=float(state["value"]) if state else None,
            last_played_at=(
                float(played["last_played_at"])
                if played and played["last_played_at"] is not None
                else None
            ),
        )

    def select(
        self,
        service: str,
        *,
        recent_exclusion_count: int,
        audio_root: Path | None = None,
        record_play: bool = True,
        chooser: Callable[[list[ContentItem]], ContentItem] = random.choice,
        audio_validator: Callable[[ContentItem, Path], bool] | None = None,
    ) -> ContentItem | None:
        """Choose fairly and optionally record the play in one write transaction."""
        if not self.path.exists():
            return None
        with self._connect(writable=record_play) as connection:
            if record_play:
                connection.execute("BEGIN IMMEDIATE")
            rows = connection.execute(
                "SELECT * FROM content_items WHERE service = ? AND enabled = 1",
                (service,),
            ).fetchall()
            items = [self._item(row) for row in rows]
            if audio_root is not None:
                if audio_validator is not None:
                    items = [
                        item
                        for item in items
                        if item.audio_filename
                        and audio_validator(item, audio_root / item.audio_filename)
                    ]
                else:
                    items = [
                        item
                        for item in items
                        if item.audio_filename
                        and (audio_root / item.audio_filename).is_file()
                        and (audio_root / item.audio_filename).stat().st_size > 0
                    ]
            if not items:
                return None

            # Preserve at least one candidate for tiny libraries. DISTINCT prevents
            # repeated history rows from consuming the whole exclusion window.
            exclusion_limit = min(max(0, recent_exclusion_count), len(items) - 1)
            recent_ids: set[int] = set()
            if exclusion_limit:
                history = connection.execute(
                    """
                    SELECT item_id FROM playback_history
                    WHERE service = ?
                    GROUP BY item_id
                    ORDER BY MAX(id) DESC
                    LIMIT ?
                    """,
                    (service, exclusion_limit),
                ).fetchall()
                recent_ids = {int(row["item_id"]) for row in history}

            eligible = [item for item in items if item.id not in recent_ids]
            if not eligible:
                eligible = items
            lowest_count = min(item.play_count for item in eligible)
            finalists = [item for item in eligible if item.play_count == lowest_count]
            selected = chooser(finalists)

            if record_play:
                played_at = self.clock()
                connection.execute(
                    "UPDATE content_items SET play_count = play_count + 1, "
                    "last_played_at = ?, updated_at = ? WHERE id = ?",
                    (played_at, played_at, selected.id),
                )
                connection.execute(
                    "INSERT INTO playback_history(service, item_id, played_at) VALUES (?, ?, ?)",
                    (service, selected.id, played_at),
                )
                connection.execute(
                    """
                    DELETE FROM playback_history WHERE service = ? AND id NOT IN (
                        SELECT id FROM playback_history WHERE service = ?
                        ORDER BY id DESC LIMIT 1000
                    )
                    """,
                    (service, service),
                )
                connection.commit()
                selected = replace(
                    selected,
                    play_count=selected.play_count + 1,
                    last_played_at=played_at,
                    updated_at=played_at,
                )
            return selected

    def audio_items_needing_generation(
        self,
        service: str,
        audio_root: Path,
        *,
        expected_audio_hash: str | None = None,
    ) -> Iterable[ContentItem]:
        for item in self.list_items(service, enabled_only=True):
            if not item.audio_filename:
                yield item
                continue
            if expected_audio_hash is not None and item.audio_hash != expected_audio_hash:
                yield item
                continue
            path = audio_root / item.audio_filename
            if not path.is_file() or path.stat().st_size == 0:
                yield item
