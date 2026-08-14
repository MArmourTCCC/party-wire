# Party Wire

[![Tests](https://github.com/MArmourTCCC/party-wire/actions/workflows/tests.yml/badge.svg)](https://github.com/MArmourTCCC/party-wire/actions/workflows/tests.yml)

Party Wire is a small framework for building telephone information and entertainment services
behind Asterisk. Services turn local or external data into concise, telephone-ready announcements
that can be reached from SIP phones, analog adapters, PBXs, or any other endpoint Asterisk supports.
The built-in services provide local weather/time, Dial-a-Joke, Dial-a-Story, and Kids Podcast Line.
Party Wire is intentionally a simple command-line application with scheduled refreshes, not a
daemon or web service.

Party Wire uses four deliberately small service patterns:

```text
Weather
API -> generated scheduled announcement

Dial-a-Joke
short vetted content -> pre-generated TTS library

Dial-a-Story
public-domain prerecorded media -> permanent local library

Kids Podcast Line
RSS -> bounded local cache -> preprocessed episodic media
```

All four patterns keep the same call-time rule: a live telephone call performs no Internet access,
download, TTS generation, media transcoding, or slow metadata work.

The weather production call path is:

```text
partywire-weather.timer (every 5 minutes)
              |
              v
Open-Meteo -> text -> Piper -> SoX -> weather.ulaw
                                              |
                                              v
caller -> Asterisk -> Playback() -> live SayUnixTime()
```

Calls never wait for HTTP or speech synthesis. Weather responses are cached for five minutes, and
the generated audio is published atomically so Asterisk sees either the complete old file or the
complete new file. No partial announcement is exposed. The cached recording ends with “The current
time is,” and Asterisk speaks the exact time only after the call is answered.

Dial-a-Joke never uses the network or generates audio during a call. Its short AGI transaction
selects an enabled local item, avoids recent choices, records the play, and returns an existing
Asterisk playback path. The library therefore keeps working when the Internet is unavailable.

Dial-a-Story follows the same live-call rule but imports prerecorded public-domain tracks from
manually approved LibriVox children's collections. Discovery, downloading, normalization, and title
TTS occur only during refresh. Extension 612 performs two local `Playback()` operations: a short
pre-generated title introduction and the long telephone-ready story.

Kids Podcast Line follows the same local-call rule for long-form, publisher-owned episodic media.
A daily refresh reads approved RSS feeds, downloads only a small number of recent episodes,
converts them once with the shared FFmpeg/SoX pipeline, generates short title intros with Party
Wire's local TTS provider, and maintains a bounded cache. Extension 613 only selects and plays those
prepared local files.

## Layout

```text
/opt/partywire/
├── partywire/                 Python framework and built-in services
├── config/services.example.yaml  tracked configuration template
├── config/services.yaml       ignored deployment configuration
├── cache/weather.json         runtime weather API cache
├── cache/jokes/library.sqlite3  content metadata and play history
├── cache/jokes/prompt-audio/  reusable synthesized intro/outro WAVs
├── cache/stories/library.sqlite3  story metadata and play history
├── cache/podcasts/library.sqlite3  episode metadata and play history
├── media/stories/source/      optional retained compressed originals
├── media/podcasts/<show>/source/  optional retained compressed source audio
├── audio/generated/           shared announcements, fallbacks, and podcast menu
├── audio/generated/jokes/     one generated .ulaw file per joke
├── audio/generated/stories/   telephone-ready stories and short intros
├── audio/generated/podcasts/<show>/  telephone-ready episodes and intros/
├── audio/static/              future reusable recorded prompts
├── voices/                    downloaded local Piper voice models
├── logs/partywire.log         application log
├── bin/partywire              command-line launcher
├── systemd/                   weather, joke, story, and podcast units/timers
├── asterisk/                  extensions 610 through 619 dialplan example
├── scripts/install.sh         repeatable Debian setup
└── tests/                     offline pytest suite
```

Application code and configuration stay root-owned. The unprivileged `partywire` account owns only
`cache`, `audio`, `media`, `voices`, and `logs`. The installer creates this read-only Asterisk sound
link:

```text
/var/lib/asterisk/sounds/partywire -> /opt/partywire/audio/generated
```

That lets the timer replace `/opt/partywire/audio/generated/weather.ulaw` while Asterisk plays it as
`partywire/weather`. Files are mode 0644 and directories are mode 0755; nothing is world-writable.
The installer preserves the Asterisk sound directory's existing ownership and does not assume that
Asterisk runs under a Unix account named `asterisk`.

The Asterisk process needs to update only joke, story, and podcast selection history. The installer detects its runtime
account (or accepts `ASTERISK_USER=account`) and grants that account an ACL on
`/opt/partywire/cache/jokes`, `/opt/partywire/cache/stories`, and
`/opt/partywire/cache/podcasts`, plus read access to the active configuration. It does not make any
directory world-writable, add Asterisk to a broad group, or let Asterisk run imports, TTS, SoX, or
FFmpeg.

## Why Piper, FFmpeg, and SoX?

Party Wire uses Piper neural text-to-speech with the `en_US-lessac-medium` voice by default. It runs
locally, requires no account or API key, and produces substantially more natural speech than a
formant synthesizer. The installer downloads the model once into `/opt/partywire/voices`. The model
is loaded only during scheduled generation, so its startup time never delays a caller.

eSpeak NG remains supported as a lightweight fallback. Set `provider: espeak-ng`, `voice: en-us`,
and `rate: 150` if Piper is unsuitable for a particular system. `TTSProvider` isolates this choice
so future local or cloud providers do not require changes to individual services. Piper itself is
GPL-3.0-or-later; downloaded voices have their own model cards and licenses, which should be reviewed
before redistributing a model.

SoX has one job: convert the TTS WAV into raw 8,000 Hz, mono, G.711 mu-law. Its `ul` output format
is directly playable by Asterisk as a `.ulaw` sound and avoids call-time transcoding.
For long-form stories, FFmpeg first decodes provider MP3/OGG/M4A media to PCM WAV because it handles
real-world compressed files more reliably than SoX's optional format decoders. SoX then performs
the final normalization and telephone-format conversion. Both operations occur only during import.

Podcasts reuse that same long-form FFmpeg/SoX pipeline for formats such as MP3 and AAC/M4A. A
successful decode validates the downloaded media before atomic publication; no decoder or
transcoder runs after a caller dials.

## Debian installation

The included installer targets Debian 13 and Debian-derived systems, including Raspberry Pi OS.
Party Wire itself is not tied to Raspberry Pi hardware.

Required Debian packages are:

```text
python3 python3-venv ca-certificates espeak-ng sox libsox-fmt-all ffmpeg acl
```

Clone the Party Wire repository into the required deployment path:

```bash
cd /opt
sudo git clone https://github.com/MArmourTCCC/party-wire.git partywire
cd /opt/partywire
sudo cp config/services.example.yaml config/services.yaml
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
3. Creates `config/services.yaml` from the example only if it does not exist.
4. Creates `/opt/partywire/venv` and installs `requirements.txt` there.
5. Downloads the `en_US-lessac-medium` Piper voice if it is not already installed.
6. Applies narrow runtime directory ownership.
7. Installs the weather, joke, story, and podcast systemd units and enables configured timers.
8. Detects the Asterisk runtime account and grants narrow selector-state ACLs.
9. Generates short unavailable prompts without importing stories or podcast episodes.
10. Links the generated sound directory into Asterisk's sounds tree.

The default Asterisk sounds path is `/var/lib/asterisk/sounds`. If an installation uses a different
path, pass it when running the installer:

```bash
sudo ASTERISK_SOUND_DIR=/custom/asterisk/sounds ./scripts/install.sh
```

If Asterisk is stopped during installation or uses an unusual account, specify it explicitly:

```bash
sudo ASTERISK_USER=pbx ./scripts/install.sh
```

The installer is safe to rerun after an interrupted or failed installation.

To do the equivalent Python setup manually:

```bash
cd /opt/partywire
sudo python3 -m venv venv
sudo /opt/partywire/venv/bin/python -m pip install --upgrade pip
sudo /opt/partywire/venv/bin/python -m pip install -r requirements.txt
sudo install -d -o partywire -g partywire -m 0755 /opt/partywire/voices
cd /tmp
sudo -u partywire /opt/partywire/venv/bin/python -m piper.download_voices \
  --data-dir /opt/partywire/voices en_US-lessac-medium
```

Use the installer for ownership, sound links, and systemd rather than trying to reproduce those
steps by hand.

## Configuration

Git tracks `config/services.example.yaml` and ignores `config/services.yaml`. Edit only
`services.yaml` on a deployed system; pulls can then update code and the example without touching
local coordinates or provider settings. The deployment configuration contains no credentials:

```yaml
system:
  timezone: America/New_York
  temp_dir: /opt/partywire/cache
  audio_dir: /opt/partywire/audio/generated
  media_dir: /opt/partywire/media
  static_audio_dir: /opt/partywire/audio/static
  log_dir: /opt/partywire/logs

tts:
  provider: piper
  voice: en_US-lessac-medium
  fallback_voice: en_US-lessac-medium
  model_dir: /opt/partywire/voices
  length_scale: 1.0

services:
  weather:
    enabled: true
    # Placeholder coordinates; replace before deployment.
    latitude: 0.0
    longitude: 0.0
    units: fahrenheit
    cache_seconds: 300

  jokes:
    enabled: true
    provider: jokeapi
    minimum_library_size: 50
    recent_exclusion_count: 10
    # Set either text value to "" to omit that spoken segment.
    intro_text: "Here's your joke."
    lead_in_seconds: 0.4
    intro_pause_seconds: 0.7
    punchline_pause_seconds: 1.5
    outro_text: "Thanks for calling Party Wire."
    outro_pause_seconds: 0.8
    closing_pause_seconds: 0.6

  stories:
    enabled: true
    provider: librivox
    collection_ids: [17979]
    minimum_duration_seconds: 180
    maximum_duration_seconds: 1200
    recent_exclusion_count: 20
    outro_text: "Thanks for calling Party Wire. Goodbye."
    outro_pause_seconds: 0.8
    closing_pause_seconds: 0.6
    import_limit: 25
    maximum_library_items: 250
    maximum_source_file_mb: 32
    maximum_storage_mb: 4096
    minimum_free_space_mb: 2048
    keep_source_audio: false
    title_blacklist: []
    author_blacklist: []

  podcasts:
    enabled: true
    recent_exclusion_count: 5
    # Use random to make 613 immediately choose any playable enabled show.
    multi_show_mode: menu
    default_show: wow-in-the-world
    shows:
      wow-in-the-world:
        enabled: true
        name: Wow in the World
        menu_digit: 1
        direct_extension: 614
        feed_url: https://rss.art19.com/wow-in-the-world
        cache_episode_count: 10
        keep_source_audio: false
        max_media_bytes: 250000000
        include_title_patterns:
          - ".*"
        exclude_title_patterns:
          - "^Trailer"
```

When Piper is selected, the installer downloads `voice`. If that model cannot be provisioned, it
downloads `fallback_voice` instead. Runtime synthesis also selects the fallback whenever the primary
model or its matching `.onnx.json` file is absent. Set `fallback_voice` to an empty value to disable
fallback behavior.

The example's `0.0, 0.0` coordinates are intentionally non-personal placeholders. Replace both
values in `services.yaml` before enabling the timer. Open-Meteo requires no API key. A future
credential can be supplied as `${VARIABLE_NAME}` in YAML;
Party Wire rejects an unset variable instead of silently using an empty value. An optional
`config/secrets.yaml` deep-merges over the main file and is excluded by `.gitignore`. Its location
can instead be set with `PARTYWIRE_SECRETS_FILE`. Keep either secrets source readable only by the
service account and root.

`minimum_library_size` controls the initial Dial-a-Joke population target. Later weekly refreshes
try to add a small batch without deleting existing items. `recent_exclusion_count` controls how
many distinct recent jokes are avoided; selection automatically reduces that window for a tiny
library so at least one item remains playable.

The story example is intentionally conservative for a 16 GB SD card. Imports stop when retained
story media would exceed 4 GB, and also stop before a conversion would leave less than 2 GB free on
the filesystem. The second guard protects the operating system even when logs, packages, or other
data consume space outside Party Wire. `keep_source_audio: false` removes the compressed download
after successful conversion; enable it only if future reprocessing is worth the extra storage.
Raw 8 kHz mu-law uses about 480 KB per minute (about 4.8 MB for a ten-minute story), before the much
smaller title intro. `maximum_source_file_mb` limits both declared and streamed download size.

`collection_ids` is an allowlist, not a broad catalog search. The example uses the reviewed
LibriVox Children's Short Works volume 50. Duration and English-language filters are applied to
every track, followed by optional title and author blocklists. Public-domain status is not a content
safety rating: run `stories list` after importing, inspect questionable items with `stories info`,
and disable them. Disabled records remain visible and are never selected.

The story outro is one small shared recording rather than a copy appended to every long story.
`outro_pause_seconds` leaves a beat after the source recording, and `closing_pause_seconds` leaves
a short tail after the spoken ending before hangup. Changing the text, pacing, TTS provider, or
voice regenerates the shared outro during `stories init` or the next refresh. Set `outro_text: ""`
to disable it.

The remaining joke settings shape the recording without adding work to the live call. The opening
beat prevents speech from starting immediately after answer, `intro_text` frames the service, and
`intro_pause_seconds` separates it from the joke. `punchline_pause_seconds` applies only between a
two-part setup and punchline. `outro_pause_seconds` separates the joke from `outro_text`, while
`closing_pause_seconds` leaves a short tail before Asterisk hangs up. Every duration is in seconds
and accepts decimals from 0 through 10. Set `intro_text` or `outro_text` to an empty string to omit
that phrase.

`services.podcasts.shows` is an allowlist: callers cannot supply a feed or media URL. The initial
approved show is Wow in the World. `cache_episode_count` bounds locally playable episodes and
`recent_exclusion_count` controls telephone variety. Include/exclude patterns are generic regular
expressions applied to RSS titles; the example accepts the show's normal formats while excluding
titles beginning with “Trailer.” Review a feed before approving another show rather than adding
brittle show-specific logic to the core parser.

`multi_show_mode` controls extension 613 when more than one show is enabled. `menu` generates a local
prompt such as “For Wow in the World, dial 1”; every enabled show then needs a unique `menu_digit`
and `direct_extension`. `random` skips caller input and randomly chooses among enabled shows that
currently have playable cached episodes. Menu digits and direct extensions are optional in random
mode, which makes 613 a single rotary-friendly entry point for the entire approved collection.
With only one enabled show, 613 starts it immediately in either mode.

`keep_source_audio: false` is the storage-friendly default. After a successful transcode, Party Wire
deletes the compressed download and retains only telephone-ready mu-law audio. Mu-law uses roughly
480 KB per minute, so a 25-minute episode is about 12 MB. Keeping compressed originals can make
future reprocessing easier but consumes that source space in addition to the larger mu-law cache.

## CLI

Normal manual generation should run as the same account as systemd:

```bash
sudo -u partywire /opt/partywire/bin/partywire weather
sudo -u partywire /opt/partywire/bin/partywire weather --force
sudo -u partywire /opt/partywire/bin/partywire weather --text-only
sudo -u partywire /opt/partywire/bin/partywire jokes --refresh
sudo -u partywire /opt/partywire/bin/partywire jokes --text-only
sudo -u partywire /opt/partywire/bin/partywire jokes
sudo -u partywire /opt/partywire/bin/partywire jokes list
sudo -u partywire /opt/partywire/bin/partywire jokes disable 23
sudo -u partywire /opt/partywire/bin/partywire jokes enable 23
sudo -u partywire /opt/partywire/bin/partywire stories refresh
sudo -u partywire /opt/partywire/bin/partywire stories list
sudo -u partywire /opt/partywire/bin/partywire stories status
sudo -u partywire /opt/partywire/bin/partywire stories info 4
sudo -u partywire /opt/partywire/bin/partywire stories disable 4
sudo -u partywire /opt/partywire/bin/partywire stories enable 4
sudo -u partywire /opt/partywire/bin/partywire stories play-next
sudo -u partywire /opt/partywire/bin/partywire podcasts refresh wow-in-the-world --limit 2
sudo -u partywire /opt/partywire/bin/partywire podcasts refresh
sudo -u partywire /opt/partywire/bin/partywire podcasts list
sudo -u partywire /opt/partywire/bin/partywire podcasts status
sudo -u partywire /opt/partywire/bin/partywire podcasts episodes wow-in-the-world
sudo -u partywire /opt/partywire/bin/partywire podcasts info wow-in-the-world EPISODE_ID
sudo -u partywire /opt/partywire/bin/partywire podcasts disable wow-in-the-world EPISODE_ID
sudo -u partywire /opt/partywire/bin/partywire podcasts enable wow-in-the-world EPISODE_ID
sudo -u partywire /opt/partywire/bin/partywire podcasts next wow-in-the-world
/opt/partywire/bin/partywire list
/opt/partywire/bin/partywire status
```

The installer also creates `/usr/local/bin/partywire`, so `partywire list` and `partywire status`
work directly. Generating audio still needs `sudo -u partywire` because runtime directories are not
world-writable.

Example text-only output:

```text
Good afternoon. The current temperature is 84 degrees with partly cloudy skies. Today's high is 88 degrees and the low is 71. There is a 30 percent chance of precipitation. Expect light rain for the rest of today. The current time is
```

`--force` bypasses a fresh cache for the API request. If that request fails, Party Wire still uses
any stale cache. `--text-only` performs weather retrieval and formatting but skips both Piper and
SoX. Its output ends at the time lead-in because the Asterisk dialplan supplies the live time.

For jokes, the first explicit `--refresh` fetches provider-filtered candidates, applies the local
safety filter, deduplicates normalized text, and generates missing audio. It attempts to reach at
least 50 accepted items with the example configuration. Plain `partywire jokes` performs only local
maintenance, audits enabled library items against the current safety policy, and never calls the
provider. It also regenerates audio whose saved render profile differs from the current pacing or
TTS configuration. Joke `--text-only` previews a local item without recording a telephone play.
`list`, `disable`, and `enable` provide manual review controls; IDs may be entered with or without
leading zeroes.

Example joke preview:

```text
Why did the bicycle fall over?

Because it was two tired.
```

The first podcast refresh considers only the newest configured cache window, applies title filters,
and downloads up to ten playable episodes with the example settings. `--limit 2` is the recommended
first Raspberry Pi test: it caps newly processed episodes without changing the permanent cache size.
Later refreshes skip unchanged prepared episodes, add newly published items, and evict the oldest
cached episodes above the configured limit. A feed failure leaves the current cache untouched and
exits nonzero for systemd. `podcasts next` performs no network work; it selects local content and
prints the intro and episode paths that Asterisk would receive.

## Dial-a-Joke content library and safety

Dial-a-Joke uses a single SQLite file because SQLite provides atomic selection/play-count updates
for simultaneous callers without a server. The schema is intentionally reusable: each content item
has source metadata, normalized content hash, enabled state, generated filename, timestamps, and
play count. Future stories, trivia, riddles, and facts can use the same `ContentLibrary` while
retaining their own service name and formatter.

Refreshes use [JokeAPI](https://v2.jokeapi.dev/info/) over HTTPS with its safe mode, English locale,
safe categories, and all offensive-content blacklist flags. Party Wire then rejects malformed or
long records, provider-flagged records, disallowed categories, and an auditable local set of
prohibited terms and phrases. Exact duplicates are identified by a hash of normalized text even if
the provider changes the source ID. These layers reduce risk but cannot guarantee that every API
joke is suitable for every family. Review `partywire jokes list` after imports and disable anything
you do not want callers to hear.

Maintenance and refresh operations re-audit already-imported enabled jokes. Items newly rejected by
an updated local policy are disabled rather than deleted, so the decision remains visible in
`partywire jokes list`. This is important when safety rules improve after content has already been
generated. It does not affect play history or manually disabled items.

Each accepted item is rendered once under `/opt/partywire/audio/generated/jokes`. Two-part jokes are
synthesized as separate setup and punchline segments. The configured intro and outro are synthesized
once into `/opt/partywire/cache/jokes/prompt-audio`, then reused while SoX assembles every complete
joke file with the configured opening, internal, and closing silence. The prompt cache is keyed by
its exact text and TTS voice settings, so later imports reuse it without running Piper again. A
prompt or voice change creates a new cache entry; changing only pause timing does not. One-line jokes
need only one unique TTS operation. Failed synthesis or conversion leaves any known-good destination
untouched.

The library stores a render-profile hash with every generated file. Changing a pacing value,
intro/outro text, TTS provider, voice, speaking rate, or Piper length scale marks enabled audio as
outdated. The next `partywire jokes` or refresh regenerates those files atomically; no manual deletion
is needed. During a regeneration batch, identical intro/outro speech is never synthesized once per
joke. Log lines report `Generating cached intro speech` or `Reusing cached intro speech`, followed by
generation only for each joke's unique segment or segments.

## Dial-a-Story library and storage

The importer reads the [official LibriVox structured catalog API](https://librivox.org/api/info)
with `extended=1`, then treats suitable collection sections as individual stories. LibriVox's
catalog page and help explain that its recordings are public domain in the United States and that
individual 64 kbps MP3 tracks are available for download. Operators outside the United States must
verify local copyright status before importing.

For each accepted candidate, Party Wire records the title, author when the catalog supplies one,
narrator, collection, duration, language, source URLs, content hash, enabled state, filenames, and
play history in the shared SQLite content library. It streams the source into a temporary file,
enforces response and disk budgets, decodes it with FFmpeg, and converts it with SoX to normalized
8 kHz mono raw G.711 mu-law,
atomically publishes the result, and generates a separate title intro. It never concatenates the
intro or shared outro into the long recording. Incomplete downloads are removed, and a failed
refresh does not delete or replace any existing playable story.

Selection behaves like a fair shuffle bag: enabled files are checked locally, recent distinct IDs
are excluded, the lowest play-count group is preferred, and one of that group is selected randomly.
The selection and history update occur in one SQLite write transaction, so concurrent calls cannot
lose play counts. Tiny libraries automatically shrink the exclusion window rather than failing.

`partywire stories status` and the main `partywire status` report playable/disabled counts, retained
source size, telephone-audio size, configured cap, and current filesystem free space. Imports never
evict content automatically. If the cap is reached, review and disable content as needed; deleting
media is deliberately left as an explicit operator decision in this first version.
Party Wire also validates each raw file against the catalog duration at 8,000 bytes per second.
A truncated decoder output is not considered playable, even if the decoder returned success. A
later refresh repairs such a file atomically rather than skipping it as an existing duplicate.

## Kids Podcast Line: RSS episodic media

Podcast media is copyrighted publisher content, so Party Wire treats it as a private household
player rather than a permanent mirror or redistribution service. The publisher's RSS feed remains
the source of truth, the local cache is deliberately bounded, and no HTTP media server is exposed.
The refresh architecture is:

```text
partywire-podcasts.timer (daily)
            |
            v
approved RSS feed -> metadata/filtering -> streamed download -> FFmpeg/SoX
                                                        |          |
                                                        |          v
                                                        |    episode.ulaw
                                                        v
                                               local TTS title intro
                                                        |
                                                        v
caller -> Asterisk -> local SQLite selector -> Playback(intro) -> Playback(episode)
```

Party Wire records each episode's stable ID, preferred RSS GUID, title, publication time,
description, source/enclosure URLs, MIME type, duration, explicit marker, image URL, local filenames,
content hash, enabled state, download/play timestamps, and play count. If the publisher omits a GUID,
the enclosure URL is the fallback identity; a title alone is never considered unique. Malformed
entries are skipped individually instead of aborting the feed.

Network work has connect/read timeouts, five-redirect limits, an 8 MB feed ceiling, and a configurable
per-episode download ceiling (250 MB by default). Downloads stream to a temporary file and are
deleted after interruption or failure. FFmpeg must decode the complete source successfully before
Party Wire atomically replaces an episode's known-good `.ulaw`. Intros are separate small files, so
a corrected title or TTS setting never forces reprocessing of a long episode.

The local selector considers only enabled episodes whose intro and episode files both exist. It
excludes the last several distinct choices while preserving a candidate for tiny caches, prefers the
lowest play count, randomly breaks ties, and commits history in one SQLite transaction. One cached
episode is replayed rather than failing. Version one always starts at the beginning; resume position
is intentionally not implemented.

To approve another normal RSS podcast later, add a new entry beneath `shows` with a lowercase slug,
display name, HTTPS feed URL, cache size, and title filters. Menu mode also requires a unique
`menu_digit` and `direct_extension`; random mode does not. The parser, downloader, database,
transcoder, CLI, menu, and selector are show-generic. Do not expose a caller-entered feed or
enclosure URL.

## Asterisk integration

The repository uses extension `610` for Weather, `611` for Dial-a-Joke, `612` for Dial-a-Story,
and `613` for Kids Podcast Line. Podcast direct routes use `614` through `619`; change the whole
reserved range if those extensions conflict with your dialplan.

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
; Keep this timezone synchronized with system.timezone in services.yaml.
 same => n,SayUnixTime(${EPOCH},America/New_York,IMp)
 same => n,Hangup()

exten => 611,1,Answer()
 same => n,AGI(/opt/partywire/bin/partywire-joke-agi)
 same => n,GotoIf($["${PARTYWIRE_JOKE}" = ""]?unavailable)
 same => n,Playback(${PARTYWIRE_JOKE})
 same => n,Hangup()
 same => n(unavailable),Playback(partywire/jokes-unavailable)
 same => n,Hangup()

exten => 612,1,Answer()
 same => n,AGI(/opt/partywire/bin/partywire-story-agi)
 same => n,GotoIf($["${PARTYWIRE_STORY}" = ""]?unavailable)
 same => n,ExecIf($["${PARTYWIRE_STORY_INTRO}" != ""]?Playback(${PARTYWIRE_STORY_INTRO}))
 same => n,Playback(${PARTYWIRE_STORY})
 same => n,ExecIf($["${PARTYWIRE_STORY_OUTRO}" != ""]?Playback(${PARTYWIRE_STORY_OUTRO}))
 same => n,Hangup()
 same => n(unavailable),Playback(partywire/stories-unavailable)
 same => n,Hangup()

exten => 613,1,Answer()
 same => n,AGI(/opt/partywire/bin/partywire-podcast-agi)
 same => n,GotoIf($["${PARTYWIRE_PODCAST_MENU}" = ""]?selected:menu)
 same => n(menu),Read(PARTYWIRE_PODCAST_SELECTION,${PARTYWIRE_PODCAST_MENU},1,,2,8)
 same => n,GotoIf($["${PARTYWIRE_PODCAST_SELECTION}" = ""]?unavailable)
 same => n,AGI(/opt/partywire/bin/partywire-podcast-agi,digit:${PARTYWIRE_PODCAST_SELECTION})
 same => n(selected),GotoIf($["${PARTYWIRE_PODCAST_EPISODE}" = ""]?unavailable)
 same => n(playback),Playback(${PARTYWIRE_PODCAST_INTRO})
 same => n,Playback(${PARTYWIRE_PODCAST_EPISODE})
 same => n,Hangup()
 same => n(unavailable),Playback(partywire/podcasts-unavailable)
 same => n,Hangup()

exten => _61[4-9],1,Answer()
 same => n,AGI(/opt/partywire/bin/partywire-podcast-agi,extension:${EXTEN})
 same => n,GotoIf($["${PARTYWIRE_PODCAST_EPISODE}" = ""]?unavailable)
 same => n,Goto(613,playback)
 same => n(unavailable),Goto(613,unavailable)
```

`SayUnixTime` evaluates `${EPOCH}` when the call reaches that priority, so the hour and minute are
current even though the weather recording was generated earlier. `IMp` speaks 12-hour time with
minutes and AM/PM. Change `America/New_York` to match `system.timezone` in `services.yaml`; use a
name present under `/usr/share/zoneinfo`. Confirm that the application is available with:

```bash
sudo asterisk -rx "core show application SayUnixTime"
```

Reload and verify the dialplan:

```bash
sudo asterisk -rx "dialplan reload"
sudo asterisk -rx "dialplan show 610@internal"
```

Call the configured extension from any endpoint that can reach that context. Do not add
`System(partywire weather)` to the call path: the timer architecture gives immediate playback and
isolates callers from API or TTS delays.

The joke AGI is similarly narrow: it reads the local library, excludes recent IDs, randomly chooses
among candidates with the lowest play count, records that play in one SQLite transaction, and sets
`PARTYWIRE_JOKE`. It validates both the filename and the actual audio file before returning. If no
playable item exists, it returns an empty variable and the dialplan plays `jokes-unavailable.ulaw`.
The selector reads only the non-secret `system` and `services.jokes` YAML fields; it does not load
optional secrets or initialize any provider or TTS implementation.

The story AGI is equally narrow. It performs no HTTP, downloads, transcoding, TTS, or refresh. It
sets `PARTYWIRE_STORY_INTRO` when a generated intro exists, validates the numeric story filename
before setting `PARTYWIRE_STORY`, and sets `PARTYWIRE_STORY_OUTRO` only when the shared ending is
enabled and present. Normal Asterisk `Playback()` stops reading when the caller hangs up. If nothing
is playable, the static generated unavailable prompt is used.

The podcast AGI is equally narrow. It accepts only a configured menu digit, direct extension, or
enabled show ID, reads local SQLite metadata, records the selection, and sets the local menu, intro,
episode, and title variables. It never instantiates a feed or download client, contacts the
publisher, starts FFmpeg/SoX, or invokes TTS. Asterisk's normal `Playback()` stops as soon as the
channel hangs up; Party Wire does not spawn a detached decoder.

In `multi_show_mode: random`, the AGI checks the local cache for each enabled show, chooses uniformly
among the shows with at least one playable episode, and then applies the normal recent-aware,
low-play-count episode selection within that show. A show with an empty or damaged cache is skipped
instead of making the whole line unavailable.

Touch-tone selection on 613 uses Asterisk's `Read()` application. A rotary phone can also use the
one-digit menu only when its FXS interface or pulse-to-tone adapter reports post-answer pulses to
Asterisk as digits. That capability varies by hardware and configuration; Party Wire cannot recover
loop-disconnect pulses that never reach Asterisk. Use `multi_show_mode: random` when one input-free
extension is preferable. In menu mode, the per-show 614–619 routes provide the rotary fallback:
hang up and dial the show's full direct extension, exactly as the phone already dialed 613. Test
both paths on the actual phone and adapter before relying on the menu.

The AGI reads `multi_show_mode` from local configuration on every call, so switching to `random`
takes effect on the next call without a dialplan reload. When switching back to `menu` or changing
menu labels, run `sudo -u partywire /opt/partywire/bin/partywire podcasts prepare` once to regenerate
the local spoken prompt.

## Adding Dial-a-Joke to an existing installation

Pull the code first; the ignored deployment configuration will not obstruct or be overwritten by
the update. Add the `services.jokes` block shown above, then rerun the installer:

```bash
cd /opt/partywire
sudo git pull
sudo vi /opt/partywire/config/services.yaml
sudo ./scripts/install.sh
```

If the installer cannot detect the running Asterisk account, rerun the last command with its actual
Unix account, for example `sudo ASTERISK_USER=asterisk ./scripts/install.sh`. Install and reload the
expanded dialplan, then perform the intentionally explicit first import:

```bash
sudo install -m 0644 /opt/partywire/asterisk/extensions_partywire.conf \
  /etc/asterisk/extensions_partywire.conf
sudo asterisk -rx "dialplan reload"
sudo -u partywire /opt/partywire/bin/partywire jokes --refresh
sudo -u partywire /opt/partywire/bin/partywire jokes list
sudo -u partywire /opt/partywire/bin/partywire status
sudo asterisk -rx "dialplan show 611@partywire-services"
```

Call 611 twice after the refresh. With more than one playable item, the recent-history exclusion
normally returns a different joke on the second call. Disconnecting Internet access afterward does
not affect calls; only later refresh attempts need the provider.

After changing only joke pacing or intro/outro text, no provider refresh is required:

```bash
sudo vi /opt/partywire/config/services.yaml
sudo -u partywire /opt/partywire/bin/partywire jokes
```

That local maintenance run migrates an older library schema safely, audits existing items, and
regenerates only enabled audio with an outdated render profile. Calls continue using complete old
files until each atomic replacement succeeds.

## Adding Dial-a-Story to an existing installation

The deployment configuration is intentionally not overwritten by a pull. Compare it with
`config/services.example.yaml`, add `system.media_dir` and the complete `services.stories` block
shown above, then rerun the safe installer. The installer creates directories, installs the AGI and
weekly timer, grants the narrow history ACL, and generates only the unavailable prompt. It does not
download stories.

```bash
cd /opt/partywire
sudo git pull
sudo vi /opt/partywire/config/services.yaml
sudo ./scripts/install.sh
sudo install -m 0644 /opt/partywire/asterisk/extensions_partywire.conf \
  /etc/asterisk/extensions_partywire.conf
sudo asterisk -rx "dialplan reload"
sudo -u partywire /opt/partywire/bin/partywire stories refresh
sudo -u partywire /opt/partywire/bin/partywire stories list
sudo -u partywire /opt/partywire/bin/partywire stories status
sudo asterisk -rx "dialplan show 612@partywire-services"
```

Review the imported titles and use `stories info`, `disable`, and `enable` before treating the
library as family-approved. Call 612 twice to verify different local selections. Disconnecting the
network afterward will not affect story calls.

## Adding Kids Podcast Line to `/opt/partywire`

The deployment configuration is ignored by Git and is never overwritten. Pull the update, compare
`config/services.example.yaml`, and add the `services.podcasts` block shown above to the existing
`/opt/partywire/config/services.yaml`. Preserve all existing service settings.

```bash
cd /opt/partywire
sudo git pull
sudo vi /opt/partywire/config/services.yaml
sudo ./scripts/install.sh
sudo install -m 0644 /opt/partywire/asterisk/extensions_partywire.conf \
  /etc/asterisk/extensions_partywire.conf
```

The installer adds FFmpeg/feedparser, secure runtime directories, the AGI, unavailable prompt, and
daily systemd timer, but intentionally downloads no episodes. Start with two episodes:

```bash
sudo -u partywire /opt/partywire/bin/partywire \
  podcasts refresh wow-in-the-world --limit 2
/opt/partywire/bin/partywire podcasts status
/opt/partywire/bin/partywire podcasts episodes wow-in-the-world
sudo asterisk -rx "dialplan reload"
sudo asterisk -rx "dialplan show 613@partywire-services"
```

Call 613 twice. With two playable items it should normally select a different episode on the second
call. Then disconnect Internet access and call again: both the generated intro and full episode must
still play locally. Once the small test succeeds, populate the full configured cache:

```bash
sudo -u partywire /opt/partywire/bin/partywire podcasts refresh wow-in-the-world
sudo systemctl status partywire-podcasts.timer --no-pager
```

## Upgrading an existing eSpeak installation

Older Party Wire versions tracked `config/services.yaml`. Migrate it once before pulling the version
that introduces ignored deployment configuration and Piper:

```bash
cd /opt/partywire
sudo cp -a config/services.yaml /tmp/partywire-services.yaml
sudo git restore config/services.yaml
sudo git pull
sudo install -o root -g partywire -m 0640 \
  /tmp/partywire-services.yaml config/services.yaml
```

The copy under `/tmp` protects the local coordinates while Git removes its tracked copy. From this
point onward, `config/services.yaml` is ignored and ordinary pulls will not conflict with it.

Rerun the installer to add the Piper runtime and voice model:

```bash
cd /opt/partywire
sudo ./scripts/install.sh
sudo vi /opt/partywire/config/services.yaml
```

Set the `tts` section to the Piper example above. Then install the updated dialplan and regenerate
the announcement:

```bash
sudo install -m 0644 /opt/partywire/asterisk/extensions_partywire.conf \
  /etc/asterisk/extensions_partywire.conf
sudo asterisk -rx "dialplan reload"
sudo systemctl start partywire-weather.service
```

Compare local settings against `config/services.example.yaml` when new configuration options are
introduced. Preserve the deployment's actual coordinates and timezone, and keep the `SayUnixTime`
timezone in the dialplan synchronized with `system.timezone`.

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

Only weather data and the time lead-in are cached. Asterisk appends the current time during every
call, independently of the five-minute weather refresh schedule.

Jokes refresh weekly on Sunday morning with a randomized delay. Starting the timer does not perform
the first large import; do that explicitly after installation and review the result:

```bash
sudo -u partywire /opt/partywire/bin/partywire jokes --refresh
sudo -u partywire /opt/partywire/bin/partywire jokes list
sudo systemctl status partywire-jokes.timer --no-pager
sudo systemctl list-timers partywire-jokes.timer --all
sudo systemctl start partywire-jokes.service
sudo journalctl -u partywire-jokes.service -n 100 --no-pager
```

Stories refresh weekly on Wednesday morning with a randomized delay. The first refresh is explicit;
subsequent timer runs discover additions without redownloading playable items:

```bash
sudo systemctl status partywire-stories.timer --no-pager
sudo systemctl list-timers partywire-stories.timer --all
sudo systemctl start partywire-stories.service
sudo journalctl -u partywire-stories.service -n 100 --no-pager
```

Kids Podcast Line polls approved feeds daily with a randomized delay. Manual starts use the same
unprivileged account and are safe while calls use the previous cache:

```bash
sudo systemctl status partywire-podcasts.timer --no-pager
sudo systemctl list-timers partywire-podcasts.timer --all
sudo systemctl start partywire-podcasts.service
sudo journalctl -u partywire-podcasts.service -n 100 --no-pager
```

## Failure behavior

- A fresh cache avoids an HTTP request.
- An Open-Meteo failure uses stale cached data and logs a warning.
- If neither API data nor cache exists, the first run publishes a short unavailable announcement and
  exits nonzero so systemd records the failure.
- If playable audio already exists during a total data failure, it is preserved.
- TTS and SoX failures occur before the atomic rename, so the existing file remains untouched.
- Invalid configuration exits nonzero with a clear terminal and log message.
- Responses have connect/read timeouts and a 1 MB size ceiling.
- A joke-provider failure preserves the complete local library and all generated files. The refresh
  exits nonzero so systemd records the failure, while extension 611 remains fully operational.
- A disabled or audio-missing joke is never selected. If nothing is playable, callers receive the
  pre-generated unavailable prompt.
- Existing jokes rejected by a newer safety policy are disabled during maintenance or refresh, not
  deleted. Audio regeneration failures preserve the last complete file and remain pending for retry.
- SQLite serializes selection updates, so concurrent calls cannot corrupt play counts or history.
- A story-provider or download failure preserves existing local stories. Partial downloads are
  removed, failed new records are disabled, and a later refresh can retry them.
- Story imports stop at either the configured library cap or free-space reserve. Nothing is
  automatically evicted, and the live selector remains available after a refresh failure.
- A story file whose size is inconsistent with its catalog duration is excluded from calls and
  regenerated by the next refresh.
- RSS or media failure preserves all currently playable podcast files and exits nonzero. Partial
  downloads and conversions remain hidden and are cleaned up; cache eviction happens only after a
  successful feed read and never removes an episode marked as processing.
- A disabled or missing-audio podcast episode is not selected. If no complete cached episode exists,
  extension 613 plays the pre-generated `podcasts-unavailable.ulaw` prompt.

Application logs are in `/opt/partywire/logs/partywire.log`; systemd also captures console output.

## Tests

Tests never call live weather, joke, story, or podcast APIs. They use fake clients and local RSS
fixtures and cover code translation, spoken text, freshness, stale-cache fallback, configuration,
joke normalization and filtering, duplicate
detection, fair/recent-aware selection, play metadata, failure preservation, AGI output, and atomic
audio publication. Podcast tests additionally cover enclosure/GUID handling, malformed items,
generic filters, bounded eviction, interrupted cleanup, failure preservation, generated intros,
multi-show configuration, status, and local Asterisk paths.

```bash
cd /opt/partywire
/opt/partywire/venv/bin/python -m pip install -r requirements-dev.txt
/opt/partywire/venv/bin/python -m pytest
```

## Adding another service

A scheduled announcement service needs one module, configuration, and one registry entry. For example,
`partywire/services/facts.py` would subclass `Service`, set `name` and `output_filename`, and
implement `generate_text()`:

```python
class FactsService(Service):
    name = "facts"
    output_filename = "facts.ulaw"

    def generate_text(self, *, force: bool = False) -> str:
        return choose_age_appropriate_story(self.settings)
```

Register `"facts": FactsService` in `SERVICE_REGISTRY`, add `services.facts` to YAML, and add a
timer only if the content should be pre-generated. The existing CLI, TTS, SoX conversion, atomic
publication, logging, and failure preservation are reused. Interactive services such as trivia or
voice AI can later use the same configuration and service boundaries while adding an Asterisk AGI
adapter; they do not require rewriting weather or the core audio publisher.

Static recordings belong in `/opt/partywire/audio/static`, separate from generated announcements.
Future services can compose them before publication or expose them through an additional read-only
Asterisk sound link.

A library-style service can instead reuse `ContentLibrary` for per-item metadata, enabled state,
deduplication, fair selection, and playback history. It supplies its own provider adapter, local
safety/validation policy, spoken formatter, and maintenance command. The tiny AGI pattern can then
return an already-generated playback path without moving network or TTS work into the call path.

## Contributing

Bug reports and pull requests are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md) for how to run the
test suite, coding conventions, and what a good pull request looks like. Report security issues
privately per [SECURITY.md](SECURITY.md) rather than as a public issue.

## License

Party Wire is released under the [MIT License](LICENSE).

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

If Piper synthesis or conversion fails, confirm the model, runtime, and SoX:

```bash
ls -lh /opt/partywire/voices/en_US-lessac-medium.onnx*
/opt/partywire/venv/bin/python -m piper --help
sox --version
sudo -u partywire /opt/partywire/venv/bin/python -m piper \
  -m /opt/partywire/voices/en_US-lessac-medium.onnx \
  -f /tmp/partywire-piper-test.wav -- "Party Wire audio test"
soxi /tmp/partywire-piper-test.wav
```

The Piper test should create a RIFF/WAVE file with a nonzero duration. ONNX Runtime may log warnings
about missing GPU devices on a CPU-only system; these are harmless. Party Wire then uses SoX to
create the final telephone-format file.

If extension 611 always reaches the unavailable prompt, inspect the local library and generated
files first:

```bash
sudo -u partywire /opt/partywire/bin/partywire status
sudo -u partywire /opt/partywire/bin/partywire jokes list
ls -lh /opt/partywire/audio/generated/jokes/
sudo -u partywire /opt/partywire/bin/partywire jokes
sudo tail -n 100 /opt/partywire/logs/partywire.log
```

Then verify AGI execution and the narrow ACL. Replace `asterisk` below if the daemon uses another
account:

```bash
ps -eo user,comm | grep '[a]sterisk'
getfacl /opt/partywire/cache/jokes /opt/partywire/config/services.yaml
sudo -u asterisk /opt/partywire/bin/partywire-joke-agi </dev/null
sudo asterisk -rx "dialplan show 611@partywire-services"
```

If extension 613 reaches the unavailable prompt, verify the cache without contacting the feed:

```bash
sudo -u partywire /opt/partywire/bin/partywire podcasts status
sudo -u partywire /opt/partywire/bin/partywire podcasts episodes wow-in-the-world
sudo -u partywire /opt/partywire/bin/partywire podcasts next wow-in-the-world
ls -lh /opt/partywire/audio/generated/podcasts/wow-in-the-world/
getfacl /opt/partywire/cache/podcasts /opt/partywire/config/services.yaml
sudo -u asterisk /opt/partywire/bin/partywire-podcast-agi wow-in-the-world </dev/null
sudo asterisk -rx "dialplan show 613@partywire-services"
```

For refresh failures, confirm FFmpeg and inspect both logs. Do not delete the current cache before
diagnosing; it is intentionally preserved for offline calls.

```bash
ffmpeg -version
sudo systemctl start partywire-podcasts.service
sudo journalctl -u partywire-podcasts.service -n 100 --no-pager
sudo tail -n 100 /opt/partywire/logs/partywire.log
```

If the installer could not detect the process account, rerun it with
`sudo ASTERISK_USER=actual-account ./scripts/install.sh`. Do not solve an AGI permission error by
making `/opt/partywire/cache` or generated audio world-writable.

If extension 612 reaches the unavailable prompt or imports stop, inspect the local state and both
storage guards before retrying:

```bash
sudo -u partywire /opt/partywire/bin/partywire stories status
sudo -u partywire /opt/partywire/bin/partywire stories list
du -sh /opt/partywire/media/stories /opt/partywire/audio/generated/stories
df -h /opt/partywire
sudo tail -n 100 /opt/partywire/logs/partywire.log
getfacl /opt/partywire/cache/stories /opt/partywire/config/services.yaml
sudo -u asterisk /opt/partywire/bin/partywire-story-agi </dev/null
sudo asterisk -rx "dialplan show 612@partywire-services"
```

A metadata failure may be transient; a storage-limit message requires freeing disk space or making
an intentional configuration change. Keep a meaningful free-space reserve on an SD card. Do not
raise `maximum_storage_mb` merely to override `minimum_free_space_mb`—the checks protect different
failure modes.

Party Wire does not configure phones, gateways, analog adapters, or PBX hardware. Those components
only need an Asterisk dialplan path to the generated announcement. A typical call path is:

```text
telephone endpoint -> Asterisk -> Party Wire dialplan extension -> generated announcement
```
