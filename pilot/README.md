# Case Files | a voice-controlled podcast line

Dial 24 (Asterisk 614) to listen to [Young Ben Franklin, season two](https://gzmshows.com/shows/young-ben-franklin/). The installer downloads the eight publisher episodes in advance from [ART19](https://rss.art19.com/gzm-young-ben-franklin) using the existing Party Wire downloader and converter. No podcast audio is committed. Piper only speaks navigation and titles. The feed can contain ads. Only the eight named episodes qualify. Missing or ambiguous feed entries stop setup. This is a single-season pilot.

## On the Pi

Confirm 24 routes to 614 and check for other users of that shortcut first.

    sudo asterisk -rx 'dialplan show 24@from-ht881'
    sudo asterisk -rx 'dialplan show 614@partywire-services'

The exact 614 entry replaces the default direct podcast shortcut, including Wow if assigned there. 23/613 keeps its own behavior. Requires Party Wire with podcast support in /opt/partywire, default Lessac voice, Debian python3-venv, ffmpeg, SoX, curl, and the partywire account. The installer uses the running Asterisk daemon’s effective user for bookmarks and preflight checks. If detection is ambiguous, inspect `ps -C asterisk -o pid,euser:32,args` and pass the verified account as `sudo ASTERISK_USER=actual_account bash pilot/install.sh alice james`. Allow 500 MB free. From the checkout run with your own lowercase first names:

    sudo bash pilot/install.sh alice james

Rerun to upgrade an earlier pilot. Cached episodes are reused. The installer backs up extensions_partywire.conf, adds a marked route and reloads the dialplan. It leaves services.yaml alone.

Say your first name after the beep. Listen for the name, then say “continue”, “start over” (season premiere), or “change name”. Say “next” after each episode or hang up. A completed episode advances the bookmark before the next prompt. An interrupted episode resumes about ten seconds back using elapsed playback time. A hard process or power failure may lose in-episode progress. Guest starts fresh. Names select profiles, not authentication. Anyone can select another name. Speech uses short temporary files in /dev/shm, cleaned up on normal exit and hangup. No voiceprints are saved.

Check two different names, hanging up a minute into episode one for the first listener. Confirm the second starts at the beginning and the first resumes. Check 23 separately. Run offline tests from pilot with python3 -m unittest test_case. Check Asterisk console output with sudo asterisk -rvvv.

## Remove the route

    sudo bash pilot/install.sh remove

This restores the pattern route without removing the cached files or bookmarks under /opt/partywire-case.


## Panasonic disconnect detection

For an existing pilot, finish active pilot calls first. From the repository root run

    sudo bash pilot/install.sh tone-fix

This backs up the dialplan, wrapper and player, then updates only the pilot and reloads the dialplan. Verify extension 614 shows EAGI with --eagi. The player monitors incoming 8 kHz signed linear audio on descriptor 3 for four bursts near 345 and 444 Hz spaced about half a second apart. Detection uses memory only. It requires the PBX tone to reach Asterisk. A similar sound from a caller could also end playback.

Hang up during playback, wait five seconds and check with sudo asterisk -rx 'core show channels verbose'. Confirm the test channel disappeared and redial with the same name to check resume.
