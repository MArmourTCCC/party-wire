# Party Wire

Party Wire is a small framework for building telephone information and entertainment services
behind Asterisk. Services turn local or external data into concise, telephone-ready announcements
that can be reached from SIP phones, analog adapters, PBXs, or any other endpoint Asterisk supports.
The first built-in service provides local weather and time. Party Wire is intentionally a simple
command-line application with scheduled refreshes, not a daemon or web service.

The production call path is:

```text
partywire-weather.timer (every 5 minutes)
              |
              v
Open-Meteo -> text -> eSpeak NG -> SoX -> weather.ulaw
                                              |
                                              v
caller -> Asterisk dialplan -> immediate Playback()
```

Calls never wait for HTTP or speech synthesis. Weather responses are cached for five minutes, and
the generated audio is published atomically so Asterisk sees either the complete old file or the
complete new file. No partial announcement is exposed.

## Layout

```text
/opt/partywire/
├── partywire/                 Python framework and built-in services
├── config/services.yaml       local configuration
├── cache/weather.json         runtime API cache
├── audio/generated/           generated Asterisk audio
├── audio/static/              future reusable recorded prompts
├── logs/partywire.log         application log
├── bin/partywire              command-line launcher
├── systemd/                   timer and one-shot unit
├── asterisk/                  dialplan example
├── scripts/install.sh         repeatable Debian setup
└── tests/                     offline pytest suite
```

Application code and configuration stay root-owned. The unprivileged `partywire` account owns only
`cache`, `audio`, and `logs`. The installer creates this read-only Asterisk sound link:

```text
/var/lib/asterisk/sounds/partywire -> /opt/partywire/audio/generated
```

That lets the timer replace `/opt/partywire/audio/generated/weather.ulaw` while Asterisk plays it as
`partywire/weather`. Files are mode 0644 and directories are mode 0755; nothing is world-writable.
The installer preserves the Asterisk sound directory's existing ownership and does not assume that
Asterisk runs under a Unix account named `asterisk`.

## Why eSpeak NG and SoX?

Version one uses `espeak-ng` because Debian supplies it across common architectures, it is compact,
and it requires neither an account nor a separately downloaded model. Piper sounds better but adds
model selection, storage, and deployment work. `TTSProvider` isolates this choice so a Piper or
cloud provider can be added later without changing individual services.

SoX has one job: convert the TTS WAV into raw 8,000 Hz, mono, G.711 mu-law. Its `ul` output format
is directly playable by Asterisk as a `.ulaw` sound and avoids call-time transcoding.

## Debian installation

The included installer targets Debian 13 and Debian-derived systems, including Raspberry Pi OS.
Party Wire itself is not tied to Raspberry Pi hardware.

Required Debian packages are:

```text
python3 python3-venv ca-certificates espeak-ng sox libsox-fmt-all
```

Clone the Party Wire repository into the required deployment path:

```bash
cd /opt
sudo git clone https://github.com/MArmourTCCC/party-wire.git partywire
cd /opt/partywire
sudo vi config/services.yaml
```

Set the latitude, longitude, and timezone for the service's location. Then run:

```bash
cd /opt/partywire
sudo ./scripts/install.sh
```

The safe-to-rerun installer performs these operations:

1. Installs the Debian packages above.
2. Creates the non-login `partywire` system account.
3. Creates `/opt/partywire/venv` and installs `requirements.txt` there.
4. applies narrow runtime directory ownership.
5. Installs and starts the systemd timer.
6. Links the generated sound directory into Asterisk's sounds tree.

The default Asterisk sounds path is `/var/lib/asterisk/sounds`. If an installation uses a different
path, pass it when running the installer:

```bash
sudo ASTERISK_SOUND_DIR=/custom/asterisk/sounds ./scripts/install.sh
```

The installer is safe to rerun after an interrupted or failed installation.

To do the equivalent Python setup manually:

```bash
cd /opt/partywire
sudo python3 -m venv venv
sudo /opt/partywire/venv/bin/python -m pip install --upgrade pip
sudo /opt/partywire/venv/bin/python -m pip install -r requirements.txt
```

Use the installer for ownership, sound links, and systemd rather than trying to reproduce those
steps by hand.

## Configuration

`config/services.yaml` contains no credentials:

```yaml
system:
  timezone: America/New_York
  temp_dir: /opt/partywire/cache
  audio_dir: /opt/partywire/audio/generated
  static_audio_dir: /opt/partywire/audio/static
  log_dir: /opt/partywire/logs

tts:
  provider: espeak-ng
  voice: en-us
  rate: 150

services:
  weather:
    enabled: true
    # Placeholder coordinates; replace before deployment.
    latitude: 0.0
    longitude: 0.0
    units: fahrenheit
    cache_seconds: 300
```

The checked-in `0.0, 0.0` coordinates are intentionally non-personal placeholders. Replace both
values before enabling the timer. Open-Meteo requires no API key. A future
credential can be supplied as `${VARIABLE_NAME}` in YAML;
Party Wire rejects an unset variable instead of silently using an empty value. An optional
`config/secrets.yaml` deep-merges over the main file and is excluded by `.gitignore`. Its location
can instead be set with `PARTYWIRE_SECRETS_FILE`. Keep either secrets source readable only by the
service account and root.

## CLI

Normal manual generation should run as the same account as systemd:

```bash
sudo -u partywire /opt/partywire/bin/partywire weather
sudo -u partywire /opt/partywire/bin/partywire weather --force
sudo -u partywire /opt/partywire/bin/partywire weather --text-only
/opt/partywire/bin/partywire list
/opt/partywire/bin/partywire status
```

The installer also creates `/usr/local/bin/partywire`, so `partywire list` and `partywire status`
work directly. Generating audio still needs `sudo -u partywire` because runtime directories are not
world-writable.

Example text-only output:

```text
Good afternoon. The current temperature is 84 degrees with partly cloudy skies. Today's high is 88 degrees and the low is 71. There is a 30 percent chance of precipitation. Expect light rain for the rest of today. The current time is 2:37 PM.
```

`--force` bypasses a fresh cache for the API request. If that request fails, Party Wire still uses
any stale cache. `--text-only` performs weather retrieval and formatting but skips both eSpeak and
SoX.

## Asterisk integration

The repository uses extension `610` as a working example. Change it to any extension appropriate
for your dialplan.

Install the supplied context:

```bash
sudo install -m 0644 /opt/partywire/asterisk/extensions_partywire.conf \
  /etc/asterisk/extensions_partywire.conf
sudo vi /etc/asterisk/extensions.conf
```

Add this preprocessor line outside all contexts in `extensions.conf`:

```ini
#include extensions_partywire.conf
```

Include the Party Wire service context from whichever dialplan context your callers use. For
example, inside an `[internal]` context:

```ini
include => partywire-services
```

The included context is deliberately only a playback operation:

```ini
[partywire-services]
exten => 610,1,Answer()
 same => n,Playback(partywire/weather)
 same => n,Hangup()
```

Reload and verify the dialplan:

```bash
sudo asterisk -rx "dialplan reload"
sudo asterisk -rx "dialplan show 610@internal"
```

Call the configured extension from any endpoint that can reach that context. Do not add
`System(partywire weather)` to the call path: the timer architecture gives immediate playback and
isolates callers from API or TTS delays.

## systemd operation

The timer runs 30 seconds after boot and every five minutes thereafter:

```bash
sudo systemctl status partywire-weather.timer --no-pager
sudo systemctl list-timers partywire-weather.timer --all
sudo systemctl start partywire-weather.service
sudo journalctl -u partywire-weather.service -n 50 --no-pager
```

After changing configuration, force an immediate refresh:

```bash
sudo systemctl start partywire-weather.service
sudo -u partywire /opt/partywire/bin/partywire status
```

The announcement's spoken time is the generation time, so it can be up to about five minutes behind
the wall clock immediately before the next refresh.

## Failure behavior

- A fresh cache avoids an HTTP request.
- An Open-Meteo failure uses stale cached data and logs a warning.
- If neither API data nor cache exists, the first run publishes a short unavailable announcement and
  exits nonzero so systemd records the failure.
- If playable audio already exists during a total data failure, it is preserved.
- TTS and SoX failures occur before the atomic rename, so the existing file remains untouched.
- Invalid configuration exits nonzero with a clear terminal and log message.
- Responses have connect/read timeouts and a 1 MB size ceiling.

Application logs are in `/opt/partywire/logs/partywire.log`; systemd also captures console output.

## Tests

Tests never call the live weather API. They use fake clients and cover code translation, spoken text,
freshness, stale-cache fallback, configuration, and atomic audio preservation.

```bash
cd /opt/partywire
/opt/partywire/venv/bin/python -m pip install -r requirements-dev.txt
/opt/partywire/venv/bin/python -m pytest
```

## Adding another service

A second service needs one module, configuration, and one registry entry. For example,
`partywire/services/stories.py` would subclass `Service`, set `name` and `output_filename`, and
implement `generate_text()`:

```python
class StoriesService(Service):
    name = "stories"
    output_filename = "stories.ulaw"

    def generate_text(self, *, force: bool = False) -> str:
        return choose_age_appropriate_story(self.settings)
```

Register `"stories": StoriesService` in `SERVICE_REGISTRY`, add `services.stories` to YAML, and add a
timer only if the content should be pre-generated. The existing CLI, TTS, SoX conversion, atomic
publication, logging, and failure preservation are reused. Interactive services such as trivia or
voice AI can later use the same configuration and service boundaries while adding an Asterisk AGI
adapter; they do not require rewriting weather or the core audio publisher.

Static recordings belong in `/opt/partywire/audio/static`, separate from generated announcements.
Future services can compose them before publication or expose them through an additional read-only
Asterisk sound link.

## Troubleshooting

If the configured weather extension says the file is missing:

```bash
ls -l /var/lib/asterisk/sounds/partywire
ls -l /opt/partywire/audio/generated/weather.ulaw
namei -l /opt/partywire/audio/generated/weather.ulaw
```

Every directory in the `namei` output should allow the Asterisk process to traverse it, and the
generated file should be readable. Party Wire uses mode 0755 for directories and 0644 for generated
audio, regardless of the account Asterisk runs under.

If weather does not refresh:

```bash
sudo -u partywire /opt/partywire/bin/partywire weather --text-only --force
sudo tail -n 100 /opt/partywire/logs/partywire.log
sudo journalctl -u partywire-weather.service -n 100 --no-pager
```

If speech synthesis or conversion fails, confirm the Debian tools:

```bash
espeak-ng --version
sox --version
sudo -u partywire espeak-ng -v en-us -s 150 \
  -w /tmp/partywire-espeak-test.wav "Party Wire audio test"
soxi /tmp/partywire-espeak-test.wav
```

The eSpeak test should create a RIFF/WAVE file with a nonzero duration. Party Wire asks eSpeak to
write this intermediate WAV directly, then uses SoX to create the final telephone-format file.

Party Wire does not configure phones, gateways, analog adapters, or PBX hardware. Those components
only need an Asterisk dialplan path to the generated announcement. A typical call path is:

```text
telephone endpoint -> Asterisk -> Party Wire dialplan extension -> generated announcement
```
