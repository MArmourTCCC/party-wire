from pathlib import Path


def test_installer_does_not_require_an_asterisk_account() -> None:
    installer = Path("scripts/install.sh").read_text(encoding="utf-8")

    assert "-o asterisk" not in installer
    assert "-g asterisk" not in installer
    assert "ASTERISK_SOUND_DIR=${ASTERISK_SOUND_DIR:-/var/lib/asterisk/sounds}" in installer


def test_installer_provisions_validated_piper_voice() -> None:
    installer = Path("scripts/install.sh").read_text(encoding="utf-8")

    assert "PIPER_VOICE=en_US-lessac-medium" in installer
    assert "-m piper.download_voices" in installer
    assert 'if [ ! -s "$PIPER_MODEL" ] || [ ! -s "$PIPER_CONFIG" ]' in installer
