from __future__ import annotations

import io
from pathlib import Path

from partywire import story_agi


def test_story_agi_sets_separate_local_intro_and_story_variables(monkeypatch) -> None:
    monkeypatch.setattr(
        story_agi,
        "_select_playback_paths",
        lambda: (
            "partywire/stories/intros/000007",
            "partywire/stories/000007",
            "partywire/stories/outro",
        ),
    )
    stdin = io.StringIO(
        "agi_request: partywire-story-agi\n\n"
        "200 result=1\n200 result=1\n200 result=1\n"
    )
    stdout = io.StringIO()

    assert story_agi.run_agi(stdin, stdout) == 0
    assert stdout.getvalue() == (
        'SET VARIABLE PARTYWIRE_STORY_INTRO "partywire/stories/intros/000007"\n'
        'SET VARIABLE PARTYWIRE_STORY "partywire/stories/000007"\n'
        'SET VARIABLE PARTYWIRE_STORY_OUTRO "partywire/stories/outro"\n'
    )


def test_story_selector_reads_only_local_state(monkeypatch, tmp_path: Path) -> None:
    config_path = tmp_path / "services.yaml"
    config_path.write_text(
        f"""
system:
  temp_dir: {tmp_path}/cache
  audio_dir: {tmp_path}/audio/generated
services:
  stories:
    enabled: true
    recent_exclusion_count: 20
""",
        encoding="utf-8",
    )
    library = story_agi.ContentLibrary(tmp_path / "cache/stories/library.sqlite3")
    library.initialize()
    item, _ = library.add(
        service="stories", source="test", source_id="1", setup=None, punchline=None,
        full_text="Local story", category="children", content_hash="hash",
        duration_seconds=1,
    )
    audio_dir = tmp_path / "audio/generated/stories"
    (audio_dir / "intros").mkdir(parents=True)
    (audio_dir / "000001.ulaw").write_bytes(b"s" * 8_000)
    (audio_dir / "intros/000001.ulaw").write_bytes(b"intro")
    (audio_dir / "outro.ulaw").write_bytes(b"outro")
    library.set_story_media(
        "stories", item.id, audio_filename="000001.ulaw",
        intro_filename="intros/000001.ulaw", source_filename=None, audio_hash="hash",
    )
    monkeypatch.setenv("PARTYWIRE_CONFIG", str(config_path))

    assert story_agi._select_playback_paths() == (
        "partywire/stories/intros/000001",
        "partywire/stories/000001",
        "partywire/stories/outro",
    )
    assert library.get_item("stories", item.id).play_count == 1
