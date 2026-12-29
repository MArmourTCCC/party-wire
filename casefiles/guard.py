"""Play already selected Party Wire clips with the shared disconnect detector."""
import re
import sys
import case

CLIPS = {
    "story": ("STORY_INTRO", "STORY", "STORY_OUTRO"),
    "podcast": ("PODCAST_INTRO", "PODCAST_EPISODE"),
    "joke": ("JOKE",),
    "weather": ("weather",),
}


def selected(kind):
    # Use channel variables instead of passing file names through dialplan arguments.
    for field in CLIPS[kind]:
        if field == "weather":
            yield "partywire/weather"
            continue
        result = case.agi("GET VARIABLE PARTYWIRE_" + field)
        match = re.fullmatch(r"200 result=1 \((partywire/[A-Za-z0-9_./-]+)\)", result.strip())
        if match and ".." not in match[1].split("/"):
            yield match[1]
        elif not field.endswith(("_INTRO", "_OUTRO")):
            raise EOFError


def playback(kind):
    clips = list(selected(kind))
    for clip in clips:
        case.agi(f'STREAM FILE {clip} ""')


if __name__ == "__main__":
    for line in sys.stdin:
        if not line.strip():
            break
    case.detector = case.Disconnect()
    try:
        playback(sys.argv[1])
    except (EOFError, BrokenPipeError):
        pass
