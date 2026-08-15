from pathlib import Path


def test_operator_service_is_installed_but_requires_opt_in_environment() -> None:
    installer = Path("scripts/install.sh").read_text(encoding="utf-8")

    assert "partywire-operator.service" in installer
    assert "/etc/partywire/operator.env" in installer
    assert "PARTYWIRE_OPERATOR_ENABLED" in installer
    assert '"$PROJECT_DIR/bin/partywire" operator prepare' in installer


def test_installer_does_not_require_an_asterisk_account() -> None:
    installer = Path("scripts/install.sh").read_text(encoding="utf-8")

    assert "-o asterisk" not in installer
    assert "-g asterisk" not in installer
    assert "ASTERISK_SOUND_DIR=${ASTERISK_SOUND_DIR:-/var/lib/asterisk/sounds}" in installer


def test_installer_provisions_validated_piper_voice() -> None:
    installer = Path("scripts/install.sh").read_text(encoding="utf-8")

    assert "load_config().tts.voice" in installer
    assert "load_config().tts.fallback_voice" in installer
    assert "load_config().tts.model_dir" in installer
    assert "-m piper.download_voices" in installer
    assert 'if ! download_piper_voice "$PIPER_VOICE"' in installer
    assert 'download_piper_voice "$PIPER_FALLBACK"' in installer


def test_installer_seeds_but_never_overwrites_local_configuration() -> None:
    installer = Path("scripts/install.sh").read_text(encoding="utf-8")

    assert 'if [ ! -e "$PROJECT_DIR/config/services.yaml" ]' in installer
    assert '"$PROJECT_DIR/config/services.example.yaml"' in installer
    assert '"$PROJECT_DIR/config/services.yaml"' in installer
    assert "Deployment configuration is deliberately untracked" in installer
    assert "placeholder coordinates must be configured" in installer


def test_installer_adds_narrow_joke_agi_permissions_and_timer() -> None:
    installer = Path("scripts/install.sh").read_text(encoding="utf-8")

    assert '"$PROJECT_DIR/cache/jokes"' in installer
    assert "setfacl" in installer
    assert "ASTERISK_USER" in installer
    assert "partywire-joke-agi" in installer
    assert "partywire-jokes.timer" in installer
    assert '"$PROJECT_DIR/bin/partywire" jokes --refresh' not in installer


def test_installer_adds_story_directories_agi_timer_without_importing() -> None:
    installer = Path("scripts/install.sh").read_text(encoding="utf-8")

    assert '"$PROJECT_DIR/cache/stories"' in installer
    assert '"$PROJECT_DIR/media/stories/source"' in installer
    assert "partywire-story-agi" in installer
    assert "partywire-stories.timer" in installer
    assert '"$PROJECT_DIR/bin/partywire" stories refresh' not in installer


def test_story_agi_launcher_runs_from_project_root() -> None:
    launcher = Path("bin/partywire-story-agi").read_text(encoding="utf-8")

    assert "PARTYWIRE_ROOT=/opt/partywire" in launcher
    assert 'cd "$PARTYWIRE_ROOT"' in launcher
    assert 'exec "$PARTYWIRE_ROOT/venv/bin/python" -m partywire.story_agi' in launcher


def test_installer_provisions_podcast_runtime_without_downloading_episodes() -> None:
    installer = Path("scripts/install.sh").read_text(encoding="utf-8")

    assert "ffmpeg" in installer
    assert '"$PROJECT_DIR/cache/podcasts"' in installer
    assert '"$PROJECT_DIR/media/podcasts"' in installer
    assert "partywire-podcast-agi" in installer
    assert "partywire-podcasts.service" in installer
    assert "partywire-podcasts.timer" in installer
    assert '"$PROJECT_DIR/bin/partywire" podcasts prepare' in installer
    assert '"$PROJECT_DIR/bin/partywire" podcasts refresh' not in installer
