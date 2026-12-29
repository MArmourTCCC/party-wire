# Case Files and playback disconnect detection

Use the existing Party Wire installation in /opt/partywire. For a new installation, first install the stock dialplan and Lessac voice. With the PBX idle run the following using your own lowercase profile names.

    sudo bash casefiles/install.sh alice james

The installer uses the existing venv and downloads the speech model and 26 episodes from the publishers. Allow 2 GB free. Back up var/case, which holds profiles, bookmarks, prompts, the speech model and cached episodes. Reinstalling keeps existing names.

If the three-show player is already working from this checkout, run the following immediately after switching to the new code while the PBX is idle. This updates the live dialplan without downloading media.

    sudo bash casefiles/install.sh routes-only

The installer backs up the dialplan and verifies EAGI routes 610 through 614. Restore the previous checkout too if a failed reload restores paths to the previous code. Reapply routes-only after replacing the live file with the stock dialplan. To restore stock playback and remove the explicit 614 entry while retaining data, run sudo bash casefiles/install.sh remove.

On 614 say your name and choose one for Young Ben Franklin season two, two for The Unexplainable Disappearance of Mars Patel season one or three for The Hollow season one. Say continue, start over or change name. Say next after an episode. Each listener has a bookmark per series. Resume replays about ten seconds. Guest starts fresh. Spoken names select profiles and provide no authentication. Publisher audio may contain ads.

Weather, jokes, stories and regular podcasts keep their original selection behavior and start fresh. During recorded playback the player listens for four bursts of the Panasonic disconnect tone on incoming EAGI audio. Similar sounds could trigger a hangup. This does not cover SayUnixTime or Read. Test by hanging up during playback and checking core show channels verbose after five seconds.

Run python3 -m unittest discover -s casefiles from the repository root for offline tests.
