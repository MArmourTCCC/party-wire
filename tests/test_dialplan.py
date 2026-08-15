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


def test_operator_dials_openai_with_secret_header_and_local_fallback() -> None:
    dialplan = Path("asterisk/extensions_partywire.conf").read_text(encoding="utf-8")

    assert "exten => 0,1,NoOp(Party Wire AI Operator)" in dialplan
    assert "PJSIP/${PARTYWIRE_OPENAI_PROJECT_ID}@partywire-openai" in dialplan
    assert "b(partywire-openai-header^s^1)" in dialplan
    assert "PJSIP_HEADER(add,X-PartyWire-Operator-Secret)" in dialplan
    assert "Playback(partywire/operator-unavailable)" in dialplan


def test_operator_refer_context_is_an_explicit_internal_allowlist() -> None:
    dialplan = Path("asterisk/extensions_partywire.conf").read_text(encoding="utf-8")
    context = dialplan.split("[partywire-operator-targets]", 1)[1]

    for extension in range(610, 614):
        assert f"exten => {extension},1,Goto(partywire-services,{extension},1)" in context
    assert "_X" not in context
    assert "include =>" not in context.split("; For example", 1)[0]
