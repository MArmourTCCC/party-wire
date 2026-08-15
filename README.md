# Party Wire

[![Tests](https://github.com/MArmourTCCC/party-wire/actions/workflows/tests.yml/badge.svg)](https://github.com/MArmourTCCC/party-wire/actions/workflows/tests.yml)

Party Wire is a self-hosted Asterisk framework for telephone information and entertainment
services. It prepares audio in the background so calls start quickly and keep working when the
Internet is unavailable.

| Extension | Service | Source | Refresh |
| --- | --- | --- | --- |
| 0 | Party Wire Operator (Mabel by default) | OpenAI Realtime native SIP | On demand |
| 610 | Weather and local time | Open-Meteo | Every 5 minutes |
| 611 | Dial-a-Joke | JokeAPI | Weekly |
| 612 | Dial-a-Story | Approved LibriVox collections | Weekly |
| 613 | Kids Podcast Line | Approved RSS feeds | Daily |
| 614–619 | Direct podcast routes | Local podcast cache | — |

During calls to the prepared services, Party Wire performs no downloads, API requests,
text-to-speech generation, or media conversion. Asterisk only selects and plays files that are
already stored locally.

The operator uses a separate optional AI control path: Asterisk sends its audio directly to OpenAI
over SIP/TLS and Party Wire handles only signed webhooks, tool calls, and allowlisted SIP transfers.
Its name is configured with `services.operator.name` and defaults to Mabel. See
[docs/operator.md](docs/operator.md) for the security model and deployment steps.

## How it works

```text
scheduled refresh -> API, catalog, or RSS -> Piper/FFmpeg/SoX -> local .ulaw audio
                                                                    |
caller -> Asterisk extension -> local selection --------------------+
```

- Weather is generated ahead of time; Asterisk speaks the current time live.
- Jokes are filtered, synthesized once, and selected from a local SQLite library.
- Stories are imported from manually approved public-domain LibriVox collections.
- Podcasts are downloaded from approved feeds into a bounded local cache.
- New audio is published atomically, so a failed refresh does not replace a working file.

## Install

The installer targets Debian 13 and Debian-derived systems, including Raspberry Pi OS. Party Wire
must be checked out at `/opt/partywire`. Asterisk should already be installed and have a working
dialplan context for your phones.

### 1. Clone and configure

```bash
cd /opt
sudo git clone https://github.com/MArmourTCCC/party-wire.git partywire
cd /opt/partywire
sudo cp config/services.example.yaml config/services.yaml
sudo vi config/services.yaml
```

At minimum:

- Replace the placeholder weather latitude and longitude.
- Set `system.timezone` for the installation.
- Review which services are enabled.
- Review the approved story collections and podcast feeds.

The complete, commented configuration is in
[`config/services.example.yaml`](config/services.example.yaml). The deployed `services.yaml` is
ignored by Git, so local settings are not overwritten by pulls.

### 2. Run the installer

```bash
cd /opt/partywire
sudo ./scripts/install.sh
```

The installer creates the `partywire` system account and Python environment, installs media tools,
downloads the configured Piper voice, installs and enables systemd timers, creates the Asterisk
sound link, and generates short fallback prompts. It is safe to rerun.

If Asterisk uses a nonstandard account or sound directory:

```bash
sudo ASTERISK_USER=pbx ./scripts/install.sh
sudo ASTERISK_SOUND_DIR=/custom/asterisk/sounds ./scripts/install.sh
```

The installer deliberately does not download jokes, stories, or podcast episodes.

### 3. Populate the local libraries

Run imports as the unprivileged service account:

```bash
sudo -u partywire /opt/partywire/bin/partywire jokes --refresh
sudo -u partywire /opt/partywire/bin/partywire stories refresh
sudo -u partywire /opt/partywire/bin/partywire \
  podcasts refresh wow-in-the-world --limit 2
```

The two-episode podcast limit keeps the first test small. After it succeeds, fill the configured
cache with:

```bash
sudo -u partywire /opt/partywire/bin/partywire podcasts refresh wow-in-the-world
```

Review imported content before making the extensions available:

```bash
sudo -u partywire /opt/partywire/bin/partywire jokes list
sudo -u partywire /opt/partywire/bin/partywire stories list
sudo -u partywire /opt/partywire/bin/partywire podcasts episodes wow-in-the-world
```

### 4. Connect Asterisk

Install the supplied dialplan context:

```bash
sudo install -m 0644 /opt/partywire/asterisk/extensions_partywire.conf \
  /etc/asterisk/extensions_partywire.conf
sudo vi /etc/asterisk/extensions_partywire.conf
```

Change the `SayUnixTime` timezone in that file to match `system.timezone`. Then add this line outside
all contexts in `/etc/asterisk/extensions.conf`:

```ini
#include extensions_partywire.conf
```

Inside the context used by your phones, include Party Wire:

```ini
[internal]
include => partywire-services
```

Reload and verify:

```bash
sudo asterisk -rx "dialplan reload"
sudo asterisk -rx "dialplan show 610@internal"
sudo asterisk -rx "dialplan show 611@partywire-services"
sudo asterisk -rx "dialplan show 612@partywire-services"
sudo asterisk -rx "dialplan show 613@partywire-services"
```

Call 610 through 613. If podcast menu mode is enabled, direct show routes use 614 through 619.
Change the reserved extension range in both the configuration and dialplan if it conflicts with an
existing system.

### 5. Check the installation

```bash
/opt/partywire/bin/partywire status
sudo systemctl list-timers 'partywire-*' --all
sudo tail -n 100 /opt/partywire/logs/partywire.log
```

## Configuration notes

Most installations only need to edit `config/services.yaml`.

| Section | Important settings |
| --- | --- |
| `system` | Timezone and runtime directories |
| `tts` | Piper voice, fallback voice, and speech speed |
| `services.weather` | Coordinates, units, and cache duration |
| `services.jokes` | Library size, recent-history window, prompts, and pauses |
| `services.stories` | Approved collections, duration filters, and storage limits |
| `services.podcasts` | Approved feeds, cache sizes, title filters, and menu behavior |
| `services.operator` | Webhook listener, restricted REFER template, and family directory |

### Content review

Provider filters are not a substitute for operator review.

- JokeAPI requests use safe mode and a local prohibited-content filter, but imported jokes should
  still be reviewed.
- `collection_ids` is an allowlist of LibriVox collection IDs. Public-domain status does not mean a
  recording is suitable for every audience. Operators outside the United States must also verify
  local copyright status.
- Podcast feeds are an allowlist. Party Wire is intended as a private household player, not a media
  mirror or redistribution service.

Disable or re-enable individual items without deleting their history:

```bash
sudo -u partywire /opt/partywire/bin/partywire jokes disable 23
sudo -u partywire /opt/partywire/bin/partywire stories disable 4
sudo -u partywire /opt/partywire/bin/partywire podcasts \
  disable wow-in-the-world EPISODE_ID
```

Use the same commands with `enable` to restore an item.

### Storage

The example story limits are conservative for a 16 GB SD card: story media is capped at 4 GB and
imports stop before free space falls below 2 GB. Both limits are enforced. Podcast caches are
bounded per show.

Raw 8 kHz G.711 mu-law audio uses about 480 KB per minute. With `keep_source_audio: false`, Party
Wire removes compressed downloads after successful conversion and retains only telephone-ready
audio. Enable source retention only when the additional storage is intentional.

### Podcast selection

`multi_show_mode: menu` asks callers to choose a show with one digit. Each enabled show needs a
unique `menu_digit` and `direct_extension`. `multi_show_mode: random` skips the menu and selects
from any enabled show with playable episodes, which is useful for rotary phones or input-free use.

If you change podcast menu labels or switch back to menu mode, regenerate the prompt:

```bash
sudo -u partywire /opt/partywire/bin/partywire podcasts prepare
```

### Secrets

The built-in services require no credentials. Future values can reference environment variables as
`${VARIABLE_NAME}` in YAML; an unset variable is rejected. An ignored `config/secrets.yaml` can
deep-merge over the main configuration, or `PARTYWIRE_SECRETS_FILE` can point to another file.

## Common commands

Use `sudo -u partywire` for commands that generate audio or modify a content library.

```bash
# Overall state
/opt/partywire/bin/partywire list
/opt/partywire/bin/partywire status

# Weather
sudo -u partywire /opt/partywire/bin/partywire weather
sudo -u partywire /opt/partywire/bin/partywire weather --force
sudo -u partywire /opt/partywire/bin/partywire weather --text-only

# Jokes
sudo -u partywire /opt/partywire/bin/partywire jokes --refresh
sudo -u partywire /opt/partywire/bin/partywire jokes --text-only
sudo -u partywire /opt/partywire/bin/partywire jokes list

# Stories
sudo -u partywire /opt/partywire/bin/partywire stories refresh
sudo -u partywire /opt/partywire/bin/partywire stories status
sudo -u partywire /opt/partywire/bin/partywire stories info STORY_ID
sudo -u partywire /opt/partywire/bin/partywire stories play-next

# Podcasts
sudo -u partywire /opt/partywire/bin/partywire podcasts refresh
sudo -u partywire /opt/partywire/bin/partywire podcasts status
sudo -u partywire /opt/partywire/bin/partywire podcasts list
sudo -u partywire /opt/partywire/bin/partywire podcasts next wow-in-the-world
```

`weather --force` bypasses a fresh API cache. If the request fails, Party Wire can still use stale
weather data. Library selection commands use only local files and never contact a provider.

## Scheduled operation

| Timer | Default schedule |
| --- | --- |
| `partywire-weather.timer` | 30 seconds after boot, then every 5 minutes |
| `partywire-jokes.timer` | Weekly, Sunday morning with a randomized delay |
| `partywire-stories.timer` | Weekly, Wednesday morning with a randomized delay |
| `partywire-podcasts.timer` | Daily with a randomized delay |

Inspect or run a service with systemd:

```bash
sudo systemctl status partywire-weather.timer --no-pager
sudo systemctl start partywire-weather.service
sudo journalctl -u partywire-weather.service -n 100 --no-pager
```

Replace `weather` with `jokes`, `stories`, or `podcasts` as needed. Application logs are also stored
in `/opt/partywire/logs/partywire.log`.

## Files and permissions

Application code and configuration remain root-owned. The unprivileged `partywire` account owns
runtime data under `cache`, `audio`, `media`, `voices`, and `logs`.

The installer creates this read-only Asterisk sound link:

```text
/var/lib/asterisk/sounds/partywire -> /opt/partywire/audio/generated
```

Asterisk receives narrow ACL access only to the joke, story, and podcast selector databases so it
can record playback history. Party Wire does not make runtime directories world-writable or allow
Asterisk to perform imports, TTS, or transcoding.

## Failure behavior

- Failed API, feed, download, TTS, or conversion work preserves existing playable audio.
- Partial downloads and conversions are hidden from callers and cleaned up.
- Missing or disabled library items are never selected.
- When no local item is playable, Asterisk uses a pre-generated unavailable prompt.
- SQLite transactions protect selection history during simultaneous calls.
- Story imports stop at the configured library cap or free-space reserve; nothing is automatically
  evicted.
- Podcast eviction happens only after a successful feed refresh.

## Troubleshooting

Start with the overall state and logs:

```bash
/opt/partywire/bin/partywire status
sudo tail -n 100 /opt/partywire/logs/partywire.log
sudo journalctl -u partywire-weather.service -n 100 --no-pager
```

### Asterisk cannot play generated audio

```bash
ls -l /var/lib/asterisk/sounds/partywire
ls -l /opt/partywire/audio/generated
namei -l /opt/partywire/audio/generated/weather.ulaw
sudo asterisk -rx "dialplan show 610@internal"
```

Generated files use mode 0644 and directories use 0755. Do not solve a permission problem by making
the cache or audio directories world-writable.

### A library extension plays the unavailable prompt

Inspect local state without contacting a provider:

```bash
sudo -u partywire /opt/partywire/bin/partywire jokes list
sudo -u partywire /opt/partywire/bin/partywire stories status
sudo -u partywire /opt/partywire/bin/partywire podcasts status
getfacl /opt/partywire/cache/jokes /opt/partywire/cache/stories \
  /opt/partywire/cache/podcasts /opt/partywire/config/services.yaml
```

If the installer could not detect Asterisk's process account, rerun it with
`sudo ASTERISK_USER=actual-account ./scripts/install.sh`.

### Story imports stop

```bash
sudo -u partywire /opt/partywire/bin/partywire stories status
du -sh /opt/partywire/media/stories /opt/partywire/audio/generated/stories
df -h /opt/partywire
```

A storage-limit message requires freeing disk space or making an intentional configuration change.
The library cap and free-space reserve protect different failure modes.

### Piper or media conversion fails

```bash
ls -lh /opt/partywire/voices/en_US-lessac-medium.onnx*
/opt/partywire/venv/bin/python -m piper --help
sox --version
ffmpeg -version
```

## Development

```bash
git clone https://github.com/MArmourTCCC/party-wire.git
cd party-wire
python3 -m venv venv
venv/bin/pip install -r requirements-dev.txt
venv/bin/python -m pytest
```

The test suite uses fake clients and local fixtures; it does not call live weather, joke, LibriVox,
or podcast services. See [CONTRIBUTING.md](CONTRIBUTING.md) for coding and pull-request guidance.

## License

Party Wire is released under the [MIT License](LICENSE).
