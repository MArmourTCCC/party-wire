#!/bin/sh
set -eu

PROJECT_DIR=/opt/partywire
SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
PIPER_VOICE=en_US-lessac-medium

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
apt-get install -y python3 python3-venv ca-certificates espeak-ng sox libsox-fmt-all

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
    "$PROJECT_DIR/logs" \
    "$PROJECT_DIR/voices"
chown -R partywire:partywire \
    "$PROJECT_DIR/cache" "$PROJECT_DIR/audio" "$PROJECT_DIR/logs" "$PROJECT_DIR/voices"
chmod 0755 "$PROJECT_DIR/bin/partywire" "$PROJECT_DIR/scripts/install.sh"

PIPER_MODEL=$PROJECT_DIR/voices/$PIPER_VOICE.onnx
PIPER_CONFIG=$PIPER_MODEL.json
if [ ! -s "$PIPER_MODEL" ] || [ ! -s "$PIPER_CONFIG" ]; then
    echo "Downloading Piper voice: $PIPER_VOICE"
    cd /tmp
    runuser -u partywire -- env XDG_CACHE_HOME="$PROJECT_DIR/cache" \
        "$PROJECT_DIR/venv/bin/python" -m piper.download_voices \
        --data-dir "$PROJECT_DIR/voices" "$PIPER_VOICE"
fi

install -m 0644 "$PROJECT_DIR/systemd/partywire-weather.service" \
    /etc/systemd/system/partywire-weather.service
install -m 0644 "$PROJECT_DIR/systemd/partywire-weather.timer" \
    /etc/systemd/system/partywire-weather.timer
ln -sfn "$PROJECT_DIR/bin/partywire" /usr/local/bin/partywire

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

echo "Party Wire installation complete."
echo "Edit $PROJECT_DIR/config/services.yaml, then test with:"
echo "  sudo -u partywire $PROJECT_DIR/bin/partywire weather --text-only"
