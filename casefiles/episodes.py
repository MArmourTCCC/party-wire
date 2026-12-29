"""Prepare the approved season from the publisher's RSS enclosures."""
from pathlib import Path
import os
import re
import tempfile
import xml.etree.ElementTree as ET

FEED = "https://rss.art19.com/gzm-young-ben-franklin"
TITLES = ("New Kid in Town", "Tamer of Lightning", "Law and Order", "Blood Will Tell",
          "The Body", "Man on Fire", "High Society", "The Future of New York")
ROOT = Path(__file__).resolve().parent

# Spoken numbers stay stable as the catalogue grows.
SHOWS = {
    "one": ("ben2", "ben-s2", "Young Ben Franklin, season two", FEED, 2, TITLES),
    "two": ("mars1", "mars-s1", "Mars Patel, season one", "https://rss.art19.com/mars-patel", 1,
            ("Code Red", "Consequences", "Gale Island", "Extraordinary", "Wings of Science",
             "The Gift", "Dance Break", "Lost and Found", "Flight", "To The Stars")),
    "three": ("hollow1", "hollow-s1", "The Hollow, season one", "https://rss.art19.com/hollow", 1,
              ("The School Teacher", "The Graveyard", "Where There's Smoke",
               "Three Heads Are Better Than One", "Speak of the Devil", "Hide and Seek",
               "Happy Halloween", "The Headless Hero")),
}


def normalize(text):
    return " ".join(text.replace("’", "'").casefold().split())


def season(data, key="one"):
    _, _, _, _, number, titles = SHOWS[key]
    items = {}
    for item in ET.fromstring(data).findall("./channel/item"):
        title = item.findtext("title", "").strip()
        match = re.fullmatch(rf"S{number} E([0-9]+): (.+)", title)
        if not match:
            continue
        n = int(match[1])
        if not 1 <= n <= len(titles) or normalize(match[2]) != normalize(titles[n-1]):
            continue
        url = next((e.get("url", "") for e in item.findall("enclosure")), "")
        if n in items or not url.startswith("https://"):
            raise ValueError(f"Ambiguous or invalid episode {n}")
        items[n] = url
    if len(items) != len(titles):
        raise ValueError(f"Expected {len(titles)} episodes for {key}, found {sorted(items)}")
    return dict(sorted(items.items()))

def prepare(folder, key="one"):
    from partywire.services.podcasts import PodcastFeedClient, PodcastDownloader, FFmpegTranscoder
    _, prefix, name, feed, _, titles = SHOWS[key]
    minimum = 180 if key != "one" else 600
    if all((folder / f"{prefix}-{n}.ulaw").is_file() and
           minimum*8000 <= (folder / f"{prefix}-{n}.ulaw").stat().st_size <= 3600*8000
           for n in range(1, len(titles)+1)):
        return
    for n, url in season(PodcastFeedClient().fetch(feed), key).items():
        dest = folder / f"{prefix}-{n}.ulaw"
        if dest.exists() and minimum*8000 <= dest.stat().st_size <= 3600*8000:
            continue
        print(f"Preparing {name} {n}/{len(titles)}: {titles[n-1]}", flush=True)
        with tempfile.TemporaryDirectory(dir=folder) as tmp:
            audio = PodcastDownloader().download(url, Path(tmp), max_bytes=150_000_000)
            output = Path(tmp) / "out.ulaw"
            FFmpegTranscoder().transcode(audio.path, output)
            if not minimum*8000 <= output.stat().st_size <= 3600*8000:
                raise ValueError(f"Unexpected duration for episode {n}")
            output.chmod(0o644)
            os.replace(output, dest)

if __name__ == "__main__":
    import sys
    for key in SHOWS:
        prepare(Path(sys.argv[1]), key)
