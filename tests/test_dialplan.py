from pathlib import Path


def test_weather_dialplan_appends_live_time_after_cached_audio() -> None:
    dialplan = Path("asterisk/extensions_partywire.conf").read_text(encoding="utf-8")

    playback = dialplan.index("Playback(partywire/weather)")
    live_time = dialplan.index("SayUnixTime(${EPOCH},America/New_York,IMp)")
    hangup = dialplan.index("Hangup()")

    assert playback < live_time < hangup
