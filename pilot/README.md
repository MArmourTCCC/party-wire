# The Case Files | voice trial

This is a three-scene original detective game for a rotary phone, not a podcast importer. No family names are bundled. Use a distinct first name per player. The caller says a name after the beep, hears it back and says "continue", "start over" or "change name". Say "next" to save and advance or "repeat" to hear the current scene. Hang up at any point. Later calls resume at the start of the unfinished scene. Guest has no saved progress. Voice selection is not authentication. Anyone can select another name.

## Before installing

On the Debian Pi check the existing wiring and routing. Dial 24 and confirm that it reaches 614 via the HT881. Check these from the shell:

    sudo asterisk -rx 'dialplan show 24@from-ht881'
    sudo asterisk -rx 'dialplan show 614@partywire-services'
    sudo asterisk -rx 'dialplan show 613@partywire-services'

The exact 614 entry takes precedence over the direct podcast pattern. This temporarily replaces the direct shortcut for any show on 614, including Wow in the example config. 23/613 and its normal menu remain independent. Check for any other routes to 614 including public IVRs before enabling. Requires the stock Party Wire path, Asterisk running as asterisk, Debian python3-venv, curl, ffmpeg and the installed Lessac Piper voice. Run from a checkout of this branch:

    sudo bash pilot/install.sh alice james

Substitute lowercase names. Model vocabulary is checked before installing the route. Use a familiar nickname if a name fails. The installer downloads Vosk and a checksum-verified model to /opt/partywire-case. It creates prompts offline using the existing Piper installation, backs up extensions_partywire.conf and reloads the dialplan. No restart. A new model is loaded per call, so expect a short startup delay. Only speak after the beep. Responses are captured for up to 4.5 seconds in temporary RAM-backed files, removed after processing. The pilot does not store voiceprints. Existing PBX recording policies are separate.

Try two names, advancing only the first, then call again with the first name. A misheard name can be changed before progress is written. Test silence and guest too. Run offline tests from pilot with python3 -m unittest test_case. If the menu does not answer, check sudo asterisk -rvvv for the route, AGI or recording errors.

## Roll back

    sudo bash pilot/install.sh remove

This removes the marked dialplan entry and reloads Asterisk. The model and bookmarks remain in /opt/partywire-case. Replacing the entire deployed dialplan from Party Wire also removes the pilot entry.
