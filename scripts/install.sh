#!/bin/sh
set -eu

PROJECT_DIR=/opt/partywire
SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)

if [ "$(id -u)" -ne 0 ]; then
    echo "Run this installer as root: sudo $SCRIPT_DIR/scripts/install.sh" >&2
    exit 1
fi

if [ "$SCRIPT_DIR" != "$PROJECT_DIR" ]; then
    echo "Party Wire must be checked out at $PROJECT_DIR before running this installer." >&2
    exit 1
fi

export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y \
    python3 python3-venv ca-certificates espeak-ng sox libsox-fmt-all ffmpeg acl

if ! getent group partywire >/dev/null 2>&1; then
    addgroup --system partywire
fi
if ! id partywire >/dev/null 2>&1; then
    adduser --system --ingroup partywire --home "$PROJECT_DIR" --no-create-home \
        --shell /usr/sbin/nologin partywire
fi

# Deployment configuration is deliberately untracked. Seed it on first
# install, but never replace local coordinates, timezone, or provider choices.
if [ ! -e "$PROJECT_DIR/config/services.yaml" ]; then
    install -o root -g partywire -m 0640 \
        "$PROJECT_DIR/config/services.example.yaml" \
        "$PROJECT_DIR/config/services.yaml"
else
    chown root:partywire "$PROJECT_DIR/config/services.yaml"
    chmod 0640 "$PROJECT_DIR/config/services.yaml"
fi

python3 -m venv "$PROJECT_DIR/venv"
"$PROJECT_DIR/venv/bin/python" -m pip install --upgrade pip
"$PROJECT_DIR/venv/bin/python" -m pip install -r "$PROJECT_DIR/requirements.txt"

install -d -o partywire -g partywire -m 0755 \
    "$PROJECT_DIR/cache" \
    "$PROJECT_DIR/audio" \
    "$PROJECT_DIR/audio/generated" \
    "$PROJECT_DIR/audio/static" \
    "$PROJECT_DIR/media" \
    "$PROJECT_DIR/media/podcasts" \
    "$PROJECT_DIR/logs" \
    "$PROJECT_DIR/voices"
install -d -o partywire -g partywire -m 0770 "$PROJECT_DIR/cache/jokes"
install -d -o partywire -g partywire -m 0770 "$PROJECT_DIR/cache/podcasts"
install -d -o partywire -g partywire -m 0755 "$PROJECT_DIR/audio/generated/jokes"
install -d -o partywire -g partywire -m 0770 "$PROJECT_DIR/cache/stories"
install -d -o partywire -g partywire -m 0755 \
    "$PROJECT_DIR/media/stories/source" \
    "$PROJECT_DIR/audio/generated/stories" \
    "$PROJECT_DIR/audio/generated/stories/intros" \
    "$PROJECT_DIR/audio/generated/podcasts"
chown -R partywire:partywire \
    "$PROJECT_DIR/cache" "$PROJECT_DIR/audio" "$PROJECT_DIR/media" \
    "$PROJECT_DIR/logs" "$PROJECT_DIR/voices"
chmod 0755 \
    "$PROJECT_DIR/bin/partywire" \
    "$PROJECT_DIR/bin/partywire-joke-agi" \
    "$PROJECT_DIR/bin/partywire-story-agi" \
    "$PROJECT_DIR/bin/partywire-podcast-agi" \
    "$PROJECT_DIR/bin/partywire-operator" \
    "$PROJECT_DIR/scripts/install.sh"

# The live AGIs need write access only to their selector libraries so they can
# record selections. ACLs avoid world-writable state and do not require an
# Asterisk restart to pick up supplementary group membership.
ASTERISK_RUNTIME_USER=${ASTERISK_USER:-}
if [ -z "$ASTERISK_RUNTIME_USER" ]; then
    ASTERISK_RUNTIME_USER=$(ps -eo user=,comm= 2>/dev/null | \
        awk '$2 == "asterisk" { print $1; exit }')
fi
if [ -z "$ASTERISK_RUNTIME_USER" ] && getent passwd asterisk >/dev/null 2>&1; then
    ASTERISK_RUNTIME_USER=asterisk
fi
if [ -n "$ASTERISK_RUNTIME_USER" ] && [ "$ASTERISK_RUNTIME_USER" != "root" ]; then
    if ! getent passwd "$ASTERISK_RUNTIME_USER" >/dev/null 2>&1; then
        echo "ASTERISK_USER names an unknown account: $ASTERISK_RUNTIME_USER" >&2
        exit 1
    fi
    setfacl -m "u:$ASTERISK_RUNTIME_USER:r" "$PROJECT_DIR/config/services.yaml"
    setfacl -m "u:$ASTERISK_RUNTIME_USER:rwx" \
        -m "d:u:$ASTERISK_RUNTIME_USER:rwx" "$PROJECT_DIR/cache/jokes"
    setfacl -m "u:$ASTERISK_RUNTIME_USER:rwx" \
        -m "d:u:$ASTERISK_RUNTIME_USER:rwx" "$PROJECT_DIR/cache/stories"
    setfacl -m "u:$ASTERISK_RUNTIME_USER:rwx" \
        -m "d:u:$ASTERISK_RUNTIME_USER:rwx" "$PROJECT_DIR/cache/podcasts"
    echo "Granted $ASTERISK_RUNTIME_USER access to the local selector state."
elif [ -z "$ASTERISK_RUNTIME_USER" ]; then
    echo "Could not detect the Asterisk runtime account." >&2
    echo "Rerun with ASTERISK_USER=account before enabling extensions 611, 612, or 613." >&2
fi

TTS_PROVIDER=$(cd "$PROJECT_DIR" && "$PROJECT_DIR/venv/bin/python" -c \
    'from partywire.config import load_config; print(load_config().tts.provider)')
if [ "$TTS_PROVIDER" = "piper" ]; then
    PIPER_VOICE=$(cd "$PROJECT_DIR" && "$PROJECT_DIR/venv/bin/python" -c \
        'from partywire.config import load_config; print(load_config().tts.voice)')
    PIPER_FALLBACK=$(cd "$PROJECT_DIR" && "$PROJECT_DIR/venv/bin/python" -c \
        'from partywire.config import load_config; print(load_config().tts.fallback_voice or "")')
    PIPER_MODEL_DIR=$(cd "$PROJECT_DIR" && "$PROJECT_DIR/venv/bin/python" -c \
        'from partywire.config import load_config; print(load_config().tts.model_dir)')

    if [ ! -d "$PIPER_MODEL_DIR" ]; then
        install -d -o partywire -g partywire -m 0755 "$PIPER_MODEL_DIR"
    fi

    download_piper_voice() {
        voice_name=$1
        model_path=$PIPER_MODEL_DIR/$voice_name.onnx
        config_path=$model_path.json
        if [ -s "$model_path" ] && [ -s "$config_path" ]; then
            return 0
        fi
        echo "Downloading Piper voice: $voice_name"
        cd /tmp
        if ! runuser -u partywire -- env XDG_CACHE_HOME="$PROJECT_DIR/cache" \
                "$PROJECT_DIR/venv/bin/python" -m piper.download_voices \
                --data-dir "$PIPER_MODEL_DIR" "$voice_name"; then
            return 1
        fi
        [ -s "$model_path" ] && [ -s "$config_path" ]
    }

    if ! download_piper_voice "$PIPER_VOICE"; then
        if [ -n "$PIPER_FALLBACK" ] && [ "$PIPER_FALLBACK" != "$PIPER_VOICE" ]; then
            echo "Could not download $PIPER_VOICE; trying fallback $PIPER_FALLBACK" >&2
            download_piper_voice "$PIPER_FALLBACK"
        else
            echo "Could not provision configured Piper voice: $PIPER_VOICE" >&2
            exit 1
        fi
    fi
fi

install -m 0644 "$PROJECT_DIR/systemd/partywire-weather.service" \
    /etc/systemd/system/partywire-weather.service
install -m 0644 "$PROJECT_DIR/systemd/partywire-weather.timer" \
    /etc/systemd/system/partywire-weather.timer
install -m 0644 "$PROJECT_DIR/systemd/partywire-jokes.service" \
    /etc/systemd/system/partywire-jokes.service
install -m 0644 "$PROJECT_DIR/systemd/partywire-jokes.timer" \
    /etc/systemd/system/partywire-jokes.timer
install -m 0644 "$PROJECT_DIR/systemd/partywire-stories.service" \
    /etc/systemd/system/partywire-stories.service
install -m 0644 "$PROJECT_DIR/systemd/partywire-stories.timer" \
    /etc/systemd/system/partywire-stories.timer
install -m 0644 "$PROJECT_DIR/systemd/partywire-podcasts.service" \
    /etc/systemd/system/partywire-podcasts.service
install -m 0644 "$PROJECT_DIR/systemd/partywire-podcasts.timer" \
    /etc/systemd/system/partywire-podcasts.timer
install -m 0644 "$PROJECT_DIR/systemd/partywire-operator.service" \
    /etc/systemd/system/partywire-operator.service
ln -sfn "$PROJECT_DIR/bin/partywire" /usr/local/bin/partywire
ln -sfn "$PROJECT_DIR/bin/partywire-operator" /usr/local/bin/partywire-operator

ASTERISK_SOUND_DIR=${ASTERISK_SOUND_DIR:-/var/lib/asterisk/sounds}
PARTYWIRE_SOUND_LINK=$ASTERISK_SOUND_DIR/partywire
# Preserve the sound directory's existing owner. Asterisk installations built
# from source do not necessarily create or use an "asterisk" Unix account.
# The generated directories are traversable and .ulaw files are read-only, so
# the Asterisk process needs no ownership or write access here.
install -d -m 0755 "$ASTERISK_SOUND_DIR"
if [ -e "$PARTYWIRE_SOUND_LINK" ] && [ ! -L "$PARTYWIRE_SOUND_LINK" ]; then
    echo "$PARTYWIRE_SOUND_LINK already exists and is not a symlink; leaving it unchanged." >&2
    exit 1
fi
ln -sfn "$PROJECT_DIR/audio/generated" "$PARTYWIRE_SOUND_LINK"

systemctl daemon-reload
if grep -Eq '^[[:space:]]*latitude:[[:space:]]*0([.]0)?[[:space:]]*$' \
        "$PROJECT_DIR/config/services.yaml" && \
   grep -Eq '^[[:space:]]*longitude:[[:space:]]*0([.]0)?[[:space:]]*$' \
        "$PROJECT_DIR/config/services.yaml"; then
    echo "Party Wire is installed, but the placeholder coordinates must be configured."
    echo "Edit $PROJECT_DIR/config/services.yaml and rerun this installer."
else
    systemctl enable --now partywire-weather.timer
    if ! systemctl start partywire-weather.service; then
        echo "Initial weather generation failed; the timer will retry in five minutes." >&2
    fi
fi

JOKES_ENABLED=$(cd "$PROJECT_DIR" && "$PROJECT_DIR/venv/bin/python" -c \
    'from partywire.config import load_config; print("yes" if load_config().services.get("jokes", {}).get("enabled", False) else "no")')
if [ "$JOKES_ENABLED" = "yes" ]; then
    # Create the schema and short failure prompt, but leave the first network
    # import as an explicit operator action.
    if ! runuser -u partywire -- "$PROJECT_DIR/bin/partywire" jokes; then
        echo "Could not initialize Dial-a-Joke; run it manually after checking TTS." >&2
    fi
    systemctl enable --now partywire-jokes.timer
else
    systemctl disable --now partywire-jokes.timer >/dev/null 2>&1 || true
    echo "Dial-a-Joke is not enabled in services.yaml; its timer was not enabled."
fi

STORIES_ENABLED=$(cd "$PROJECT_DIR" && "$PROJECT_DIR/venv/bin/python" -c \
    'from partywire.config import load_config; print("yes" if load_config().services.get("stories", {}).get("enabled", False) else "no")')
if [ "$STORIES_ENABLED" = "yes" ]; then
    # Initialize local state and fallback audio only. Story downloads remain an
    # explicit operator action so installation cannot unexpectedly fill storage.
    if ! runuser -u partywire -- "$PROJECT_DIR/bin/partywire" stories init; then
        echo "Could not initialize Dial-a-Story; check its configuration." >&2
    fi
    systemctl enable --now partywire-stories.timer
else
    systemctl disable --now partywire-stories.timer >/dev/null 2>&1 || true
    echo "Dial-a-Story is not enabled in services.yaml; its timer was not enabled."
fi

PODCASTS_ENABLED=$(cd "$PROJECT_DIR" && "$PROJECT_DIR/venv/bin/python" -c \
    'from partywire.config import load_config; print("yes" if load_config().services.get("podcasts", {}).get("enabled", False) else "no")')
if [ "$PODCASTS_ENABLED" = "yes" ]; then
    # Initialize only local state plus short fallback/menu prompts. The first
    # RSS fetch and episode downloads remain an explicit operator action.
    if ! runuser -u partywire -- "$PROJECT_DIR/bin/partywire" podcasts prepare; then
        echo "Could not initialize Kids Podcast Line; run it manually after checking TTS." >&2
    fi
    systemctl enable --now partywire-podcasts.timer
else
    systemctl disable --now partywire-podcasts.timer >/dev/null 2>&1 || true
    echo "Kids Podcast Line is not enabled in services.yaml; its timer was not enabled."
fi

# Mabel is opt-in because enabling it requires local secrets, a public HTTPS
# webhook route, and PBX-specific SIP/TLS configuration. Always prepare the
# short local fallback so dialing 0 can fail cleanly before those are ready.
if ! runuser -u partywire -- "$PROJECT_DIR/bin/partywire" operator prepare; then
    echo "Could not prepare the operator fallback prompt; check TTS." >&2
fi
if [ -r /etc/partywire/operator.env ] && \
   grep -Eiq '^PARTYWIRE_OPERATOR_ENABLED=(true|1|yes|on)$' /etc/partywire/operator.env; then
    systemctl enable --now partywire-operator.service
else
    systemctl disable --now partywire-operator.service >/dev/null 2>&1 || true
    echo "Mabel is not enabled; create /etc/partywire/operator.env after reading docs/operator.md."
fi

echo "Party Wire installation complete."
echo "Edit $PROJECT_DIR/config/services.yaml, then test with:"
echo "  sudo -u partywire $PROJECT_DIR/bin/partywire weather --text-only"
echo "Populate Dial-a-Joke explicitly with:"
echo "  sudo -u partywire $PROJECT_DIR/bin/partywire jokes --refresh"
echo "Populate Dial-a-Story explicitly with:"
echo "  sudo -u partywire $PROJECT_DIR/bin/partywire stories refresh"
echo "Populate Kids Podcast Line explicitly with a small first refresh:"
echo "  sudo -u partywire $PROJECT_DIR/bin/partywire podcasts refresh wow-in-the-world --limit 2"
