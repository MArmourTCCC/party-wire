"""Reversibly wrap the stock playback steps without changing service selection."""
from pathlib import Path
import re
import sys

PLAYER = "/opt/partywire/casefiles/guard"
BLOCKS = {
    "610": ("weather", ["Playback(partywire/weather)"]),
    "611": ("joke", ["Playback(${PARTYWIRE_JOKE})"]),
    "612": ("story", [
        'ExecIf($["${PARTYWIRE_STORY_INTRO}" != ""]?Playback(${PARTYWIRE_STORY_INTRO}))',
        'Playback(${PARTYWIRE_STORY})',
        'ExecIf($["${PARTYWIRE_STORY_OUTRO}" != ""]?Playback(${PARTYWIRE_STORY_OUTRO}))']),
    "613": ("podcast", ["Playback(${PARTYWIRE_PODCAST_INTRO})",
                        "Playback(${PARTYWIRE_PODCAST_EPISODE})"]),
}


def transform(text, remove=False):
    # Accept deployed routes from the previous release on the first upgrade.
    text = text.replace("EAGI(/opt/partywire/pilot/guard,", f"EAGI({PLAYER},")
    text = re.sub(r"^; (BEGIN|END) CASE PILOT$", r"; \1 CASE FILES", text, flags=re.M)
    lines = text.splitlines(keepends=True)
    context = ext = None
    found = set()
    for i, line in enumerate(lines):
        if line.startswith("["):
            context, ext = line.strip(), None
        if context != "[partywire-services]":
            continue
        if line.startswith("exten"):
            ext = line.partition("=>")[2].partition(",")[0].strip()
        if ext not in BLOCKS:
            continue
        kind, steps = BLOCKS[ext]
        label = "(playback)" if ext == "613" else ""
        original = [" same => n" + ("" if j else label) + "," + step + "\n"
                    for j, step in enumerate(steps)]
        guarded = [f" same => n{label},EAGI({PLAYER},{kind})\n"]
        for block in [original, guarded]:
            if lines[i:i+len(block)] == block:
                if ext in found:
                    raise ValueError(f"Duplicate playback on {ext}")
                found.add(ext)
                lines[i:i+len(block)] = original if remove else guarded
                break
    if found != set(BLOCKS):
        raise ValueError(f"Unrecognized playback layout on {sorted(set(BLOCKS)-found)}. No changes made.")
    return "".join(lines)


if __name__ == "__main__":
    path = Path(sys.argv[1])
    updated = transform(path.read_text(), sys.argv[2] == "remove")
    path.write_text(updated)
