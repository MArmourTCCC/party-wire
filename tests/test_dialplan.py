from pathlib import Path


def test_weather_dialplan_appends_live_time_after_cached_audio() -> None:
    dialplan = Path("asterisk/extensions_partywire.conf").read_text(encoding="utf-8")

    playback = dialplan.index("Playback(partywire/weather)")
    live_time = dialplan.index("SayUnixTime(${EPOCH},America/New_York,IMp)")
    hangup = dialplan.index("Hangup()")

    assert playback < live_time < hangup


def test_joke_dialplan_uses_local_agi_and_unavailable_fallback() -> None:
    dialplan = Path("asterisk/extensions_partywire.conf").read_text(encoding="utf-8")

    assert "exten => 611,1,Answer()" in dialplan
    assert "AGI(/opt/partywire/bin/partywire-joke-agi)" in dialplan
    assert "Playback(${PARTYWIRE_JOKE})" in dialplan
    assert "Playback(partywire/jokes-unavailable)" in dialplan


def test_story_dialplan_uses_local_intro_story_and_fallback() -> None:
    dialplan = Path("asterisk/extensions_partywire.conf").read_text(encoding="utf-8")

    assert "exten => 612,1,Answer()" in dialplan
    assert "AGI(/opt/partywire/bin/partywire-story-agi)" in dialplan
    assert "Playback(${PARTYWIRE_STORY_INTRO})" in dialplan
    assert "Playback(${PARTYWIRE_STORY})" in dialplan
    assert "Playback(${PARTYWIRE_STORY_OUTRO})" in dialplan
    assert "Playback(partywire/stories-unavailable)" in dialplan

    story = dialplan.index("Playback(${PARTYWIRE_STORY})")
    outro = dialplan.index("Playback(${PARTYWIRE_STORY_OUTRO})")
    hangup = dialplan.index("Hangup()", outro)
    assert story < outro < hangup


def test_podcast_dialplan_uses_only_local_agi_and_prepared_audio() -> None:
    dialplan = Path("asterisk/extensions_partywire.conf").read_text(encoding="utf-8")

    assert "exten => 613,1,Answer()" in dialplan
    assert "AGI(/opt/partywire/bin/partywire-podcast-agi)" in dialplan
    assert (
        "Read(PARTYWIRE_PODCAST_SELECTION,${PARTYWIRE_PODCAST_MENU},1,,2,8)"
        in dialplan
    )
    assert "digit:${PARTYWIRE_PODCAST_SELECTION}" in dialplan
    assert "exten => _61[4-9],1,Answer()" in dialplan
    assert "extension:${EXTEN}" in dialplan
    assert "Playback(${PARTYWIRE_PODCAST_INTRO})" in dialplan
    assert "Playback(${PARTYWIRE_PODCAST_EPISODE})" in dialplan
    assert "Playback(partywire/podcasts-unavailable)" in dialplan
    assert "System(" not in dialplan
