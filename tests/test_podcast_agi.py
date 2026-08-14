from __future__ import annotations

import hashlib
from io import StringIO
from pathlib import Path

from partywire.podcast_agi import run_agi
from partywire.services.podcasts import PodcastCandidate, PodcastLibrary


def write_config(
    path: Path,
    root: Path,
    *,
    enabled: bool = True,
    multiple: bool = False,
    multi_show_mode: str = "menu",
) -> None:
    second_show = (
        """
      brains-on:
        enabled: true
        menu_digit: 2
        direct_extension: 615
"""
        if multiple
        else ""
    )
    path.write_text(
        f"""
system:
  temp_dir: {root}/cache
  audio_dir: {root}/audio/generated
services:
  podcasts:
    enabled: {str(enabled).lower()}
    recent_exclusion_count: 5
    multi_show_mode: {multi_show_mode}
    default_show: wow-in-the-world
    shows:
      wow-in-the-world:
        enabled: true
        menu_digit: 1
        direct_extension: 614
{second_show}
""",
        encoding="utf-8",
    )


def add_ready_episode(
    root: Path, show_id: str = "wow-in-the-world"
) -> PodcastCandidate:
    key = f"agi-guid-{show_id}"
    episode = PodcastCandidate(
        id=hashlib.sha256(f"{show_id}\0{key}".encode()).hexdigest()[:20],
        show_id=show_id,
        source_guid=key,
        source_key=key,
        title='Science, "Wow" and Wonder',
        published_at=100.0,
        description="",
        source_url=None,
        media_url="https://example.test/agi.mp3",
        media_mime_type="audio/mpeg",
        duration_seconds=None,
        explicit="false",
        image_url=None,
    )
    library = PodcastLibrary(root / "cache" / "podcasts" / "library.sqlite3")
    library.initialize()
    library.upsert(episode)
    audio_root = root / "audio" / "generated" / "podcasts" / show_id
    (audio_root / "intros").mkdir(parents=True)
    (audio_root / f"{episode.id}.ulaw").write_bytes(b"audio")
    (audio_root / "intros" / f"{episode.id}.ulaw").write_bytes(b"intro")
    library.mark_ready(
        episode.show_id,
        episode.id,
        source_filename=None,
        asterisk_filename=f"{episode.id}.ulaw",
        intro_filename=f"intros/{episode.id}.ulaw",
        content_hash="hash",
        intro_hash="intro",
    )
    return episode


def test_podcast_agi_sets_only_local_prepared_playback_variables(
    tmp_path: Path, monkeypatch
) -> None:
    config = tmp_path / "services.yaml"
    write_config(config, tmp_path)
    episode = add_ready_episode(tmp_path)
    monkeypatch.setenv("PARTYWIRE_CONFIG", str(config))
    stdin = StringIO("agi_request: 613\n\n200 result=1\n200 result=1\n200 result=1\n")
    stdout = StringIO()

    assert run_agi(["wow-in-the-world"], stdin, stdout) == 0

    output = stdout.getvalue()
    assert (
        f'PARTYWIRE_PODCAST_INTRO "partywire/podcasts/wow-in-the-world/intros/{episode.id}"'
        in output
    )
    assert (
        f'PARTYWIRE_PODCAST_EPISODE "partywire/podcasts/wow-in-the-world/{episode.id}"'
        in output
    )
    assert 'PARTYWIRE_PODCAST_TITLE "Science, \\"Wow\\" and Wonder"' in output


def test_podcast_agi_selects_the_only_enabled_show_without_a_menu(
    tmp_path: Path, monkeypatch
) -> None:
    config = tmp_path / "services.yaml"
    write_config(config, tmp_path)
    episode = add_ready_episode(tmp_path)
    monkeypatch.setenv("PARTYWIRE_CONFIG", str(config))
    stdout = StringIO()

    run_agi([], StringIO("\n\n\n\n\n"), stdout)

    output = stdout.getvalue()
    assert 'PARTYWIRE_PODCAST_MENU ""' in output
    assert f'PARTYWIRE_PODCAST_EPISODE "partywire/podcasts/wow-in-the-world/{episode.id}"' in output


def test_podcast_agi_returns_menu_then_maps_touch_tone_and_direct_routes(
    tmp_path: Path, monkeypatch
) -> None:
    config = tmp_path / "services.yaml"
    write_config(config, tmp_path, multiple=True)
    episode = add_ready_episode(tmp_path)
    menu_path = tmp_path / "audio" / "generated" / "podcasts-menu.ulaw"
    menu_path.parent.mkdir(parents=True, exist_ok=True)
    menu_path.write_bytes(b"menu")
    monkeypatch.setenv("PARTYWIRE_CONFIG", str(config))

    menu_output = StringIO()
    run_agi([], StringIO("\n\n\n\n\n"), menu_output)
    assert 'PARTYWIRE_PODCAST_MENU "partywire/podcasts-menu"' in menu_output.getvalue()
    assert 'PARTYWIRE_PODCAST_EPISODE ""' in menu_output.getvalue()

    for selector in ("digit:1", "extension:614"):
        selection_output = StringIO()
        run_agi([selector], StringIO("\n\n\n\n\n"), selection_output)
        assert (
            f'PARTYWIRE_PODCAST_EPISODE "partywire/podcasts/wow-in-the-world/{episode.id}"'
            in selection_output.getvalue()
        )

    invalid_output = StringIO()
    run_agi(["digit:9"], StringIO("\n\n\n\n\n"), invalid_output)
    assert 'PARTYWIRE_PODCAST_EPISODE ""' in invalid_output.getvalue()


def test_podcast_agi_random_mode_chooses_among_playable_enabled_shows(
    tmp_path: Path, monkeypatch
) -> None:
    config = tmp_path / "services.yaml"
    write_config(config, tmp_path, multiple=True, multi_show_mode="random")
    wow_episode = add_ready_episode(tmp_path)
    brains_episode = add_ready_episode(tmp_path, "brains-on")
    monkeypatch.setenv("PARTYWIRE_CONFIG", str(config))
    monkeypatch.setattr(
        "partywire.podcast_agi.random.choice", lambda show_ids: show_ids[-1]
    )
    stdout = StringIO()

    run_agi([], StringIO("\n\n\n\n\n"), stdout)

    output = stdout.getvalue()
    assert 'PARTYWIRE_PODCAST_MENU ""' in output
    assert (
        f'PARTYWIRE_PODCAST_EPISODE "partywire/podcasts/brains-on/{brains_episode.id}"'
        in output
    )
    assert f"wow-in-the-world/{wow_episode.id}" not in output


def test_podcast_agi_random_mode_skips_enabled_shows_without_cached_audio(
    tmp_path: Path, monkeypatch
) -> None:
    config = tmp_path / "services.yaml"
    write_config(config, tmp_path, multiple=True, multi_show_mode="random")
    wow_episode = add_ready_episode(tmp_path)
    monkeypatch.setenv("PARTYWIRE_CONFIG", str(config))

    def choose(show_ids: list[str]) -> str:
        assert show_ids == ["wow-in-the-world"]
        return show_ids[0]

    monkeypatch.setattr("partywire.podcast_agi.random.choice", choose)
    stdout = StringIO()

    run_agi([], StringIO("\n\n\n\n\n"), stdout)

    assert (
        f'PARTYWIRE_PODCAST_EPISODE "partywire/podcasts/wow-in-the-world/{wow_episode.id}"'
        in stdout.getvalue()
    )


def test_podcast_agi_returns_empty_variables_when_service_is_disabled(
    tmp_path: Path, monkeypatch
) -> None:
    config = tmp_path / "services.yaml"
    write_config(config, tmp_path, enabled=False)
    monkeypatch.setenv("PARTYWIRE_CONFIG", str(config))
    stdout = StringIO()

    run_agi([], StringIO("\n\n\n\n"), stdout)

    assert 'PARTYWIRE_PODCAST_INTRO ""' in stdout.getvalue()
    assert 'PARTYWIRE_PODCAST_EPISODE ""' in stdout.getvalue()
