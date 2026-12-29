# Party Wire playback and Case Files

The normal checkout at /opt/partywire owns the player, Python environment and runtime files. The directory name pilot is retained for the feature branch. The original services.yaml and service selectors are unchanged.

## Moving an existing Case Files pilot

Wait for an idle PBX. From the temporary clone as its owner run

    cd ~/partywire-case-pilot
    git pull --ff-only
    bash pilot/migrate.sh

This transfers the checked-out branch into /opt/partywire using a local Git bundle. It switches the normal checkout to pilot/rotary-case-files and retains the prior local branch. The switch can fail if local changes conflict. It requires matching existing podcast implementation, installer and dialplan template. No merge or push is performed. A failed install can leave the checkout on the new branch. Correct the reported error and rerun before cleanup.

The installer uses the existing Party Wire venv, installs Vosk, copies profiles, cached audio, speech model and bookmarks into var/case on migration and stages new prompts. It downloads 18 additional episodes from ART19 and checks the episode lists. Allow 2 GB free. Keep all extensions idle during migration. The live dialplan is backed up and checked after reload. A failed route check restores the prior dialplan.

Test 22 and 23 by hanging up mid-playback, checking the channel clears, then redialing. Each call uses the existing selection policy and starts at the beginning, even if the selector repeats a title. Weather and jokes use the detector during recorded playback too. This does not monitor SayUnixTime or Read. Repeating Panasonic tones on incoming audio trigger release. A caller playing a similar signal could also end the call.

On 24 say your name, then one for Young Ben Franklin season two, two for The Unexplainable Disappearance of Mars Patel season one or three for The Hollow season one. Say continue, start over or change name. Say next at the end of an episode. Named profiles have separate bookmarks per show with about ten seconds of replay on resume. Guest starts fresh. Names provide selection only. Test a second series and return to your first. Ads can be included in publisher audio.

Only after testing, remove the old runtime and the temporary checkout with

    cd ~/partywire-case-pilot
    bash pilot/migrate.sh cleanup
    cd /opt/partywire

Cleanup checks for legacy dialplan references, missing migrated files and unexpected files. Resolve any warnings manually. Keep var/case backed up. The dialplan backup from before migration requires the legacy runtime, so after cleanup use the remove command below instead.

## Normal installation and maintenance

For a fresh setup complete the base Party Wire installation and install its stock dialplan first. Run the following from /opt/partywire with your own lowercase first names

    sudo bash pilot/install.sh alice james

For updates after migration, run sudo bash pilot/install.sh from /opt/partywire after updating the checkout. Existing names are retained. Reapply this step if the stock dialplan is reinstalled. To restore stock playback and drop the explicit 614 route, keeping data, run sudo bash pilot/install.sh remove.

Run offline tests with python3 -m unittest discover -s pilot.
