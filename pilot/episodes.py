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

def season(data):
    items = {}
    for item in ET.fromstring(data).findall("./channel/item"):
        title = item.findtext("title", "").strip()
        match = re.fullmatch(r"S2 E([1-8]): (.+)", title)
        if not match:
            continue
        n = int(match[1])
        if match[2] != TITLES[n-1]:
            continue
        url = item.find("enclosure").get("url", "")
        if n in items or not url.startswith("https://"):
            raise ValueError(f"Ambiguous or invalid episode {n}")
        items[n] = url
    if len(items) != len(TITLES):
        raise ValueError(f"Expected eight season two episodes, found {sorted(items)}")
    return dict(sorted(items.items()))

def prepare(folder):
    from partywire.services.podcasts import PodcastFeedClient, PodcastDownloader, FFmpegTranscoder
    for n, url in season(PodcastFeedClient().fetch(FEED)).items():
        dest = folder / f"ben-s2-{n}.ulaw"
        if dest.exists() and dest.stat().st_size >= 600*8000:
            continue
        print(f"Preparing {n}/8: {TITLES[n-1]}", flush=True)
        with tempfile.TemporaryDirectory(dir=folder) as tmp:
            audio = PodcastDownloader().download(url, Path(tmp), max_bytes=150_000_000)
            output = Path(tmp) / "out.ulaw"
            FFmpegTranscoder().transcode(audio.path, output)
            if not 600*8000 <= output.stat().st_size <= 3600*8000:
                raise ValueError(f"Unexpected duration for episode {n}")
            output.chmod(0o644)
            os.replace(output, dest)

if __name__ == "__main__":
    import sys
    prepare(Path(sys.argv[1]))
