from __future__ import annotations

import io
from pathlib import Path

from partywire import joke_agi


def test_agi_sets_validated_local_playback_variable(monkeypatch) -> None:
    monkeypatch.setattr(
        joke_agi, "_select_playback_path", lambda: "partywire/jokes/000007"
    )
    stdin = io.StringIO("agi_request: partywire-joke-agi\n\n200 result=1\n")
    stdout = io.StringIO()

    assert joke_agi.run_agi(stdin, stdout) == 0
    assert stdout.getvalue() == (
        'SET VARIABLE PARTYWIRE_JOKE "partywire/jokes/000007"\n'
    )


def test_agi_returns_empty_variable_when_library_is_unavailable(monkeypatch) -> None:
    monkeypatch.setattr(joke_agi, "_select_playback_path", lambda: "")
    stdout = io.StringIO()

    assert joke_agi.run_agi(io.StringIO("\n"), stdout) == 0
    assert stdout.getvalue() == 'SET VARIABLE PARTYWIRE_JOKE ""\n'


def test_selector_reads_only_local_config_library_and_audio(
    monkeypatch, tmp_path: Path
) -> None:
    config_path = tmp_path / "services.yaml"
    config_path.write_text(
        f"""
system:
  temp_dir: {tmp_path}/cache
  audio_dir: {tmp_path}/audio/generated
services:
  jokes:
    enabled: true
    recent_exclusion_count: 10
""",
        encoding="utf-8",
    )
    library = joke_agi.ContentLibrary(tmp_path / "cache/jokes/library.sqlite3")
    library.initialize()
    item, _ = library.add(
        service="jokes", source="test", source_id=None, setup=None, punchline=None,
        full_text="Local joke", category="Pun", content_hash="hash",
    )
    filename = f"{item.id:06d}.ulaw"
    audio_dir = tmp_path / "audio/generated/jokes"
    audio_dir.mkdir(parents=True)
    (audio_dir / filename).write_bytes(b"audio")
    library.set_audio_filename("jokes", item.id, filename)
    monkeypatch.setenv("PARTYWIRE_CONFIG", str(config_path))

    assert joke_agi._select_playback_path() == "partywire/jokes/000001"
    assert library.list_items("jokes")[0].play_count == 1
