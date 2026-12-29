"""Local voice pilot. Play the original podcast audio with independent bookmarks."""
import time
import math
import os
import select
from array import array

# 40 ms of 8 kHz signed linear audio from EAGI fd 3.
BLOCK = 320
COEFF = [2 * math.cos(2 * math.pi * hz / 8000) for hz in (345.45, 444.2)]


def band(samples, coeff):
    a = b = 0.0
    for sample in samples:
        a, b = sample + coeff * a - b, a
    return 2 * (a*a + b*b - coeff*a*b) / BLOCK


class Disconnect:
    def __init__(self):
        self.buf = bytearray()
        self.on = self.gap = self.count = 0
        self.last = None
        self.tick = 0

    def feed(self, chunk):
        self.buf.extend(chunk)
        while len(self.buf) >= 2 * BLOCK:
            samples = array("h", self.buf[:2 * BLOCK])
            del self.buf[:2 * BLOCK]
            self.tick += 1
            energy = sum(x*x for x in samples)
            tone = False
            if energy > BLOCK * 35**2:
                a, b = (band(samples, c) for c in COEFF)
                tone = min(a,b) > .12 * energy and a+b > .68 * energy
            if tone:
                self.on += 1
                self.gap = 0
            else:
                self.gap += 1
                if self.gap == 2:
                    # Expect ~255 ms bursts at ~510 ms intervals. Allow a
                    # dropped frame, but reject a sustained dial tone.
                    if 4 <= self.on <= 8:
                        spacing = self.tick - (self.last or 0)
                        self.count = self.count + 1 if self.last and 11 <= spacing <= 15 else 1
                        self.last = self.tick
                        if self.count >= 4:
                            return True
                    self.on = 0
        return False


detector = None

from episodes import SHOWS
import fcntl
import json
import re
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "var" / "case"
STATE = ROOT / "state"
PROMPTS = {
    "shows": "Say one for Young Ben Franklin, two for Mars Patel, or three for The Hollow.",
    "who": "Welcome to the Case Files. After the beep, say your first name, or say guest.",
    "retry": "I missed that. Try again after the beep.",
    "bye": "Let's try again another time. Goodbye.",
    "busy": "That detective is already on the case. Please call back later.",
    "choice": "Say continue, start over, or change name.",
    "again": "You finished the season. Say start over, or change name.",
    "between": "Say next to keep listening, or hang up and call back later.",
    "done": "That was the last episode of this season. Thanks for listening.",
    "missing": "This episode is unavailable. Please try again later.",
}
def profiles():
    return json.loads((ROOT / "profiles.json").read_text())

def build():
    for key, (_, _, name, _, _, titles) in SHOWS.items():
        for n, title in enumerate(titles, 1):
            PROMPTS[f"show-{key}-{n}"] = f"{name}. Episode {n}. {title}."
    for name in profiles():
        PROMPTS["name-" + name] = "Detective " + name + "."
    for key, text in PROMPTS.items():
        with tempfile.TemporaryDirectory() as d:
            wav = d + "/prompt.wav"
            subprocess.run([sys.executable, "-m", "piper", "-m", sys.argv[2], "-f", wav],
                           input=text.encode(), check=True)
            subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", wav, "-ar", "8000",
                            "-ac", "1", "-f", "mulaw", str(Path(sys.argv[3]) / (key + ".ulaw"))], check=True)

def agi(cmd):
    print(cmd, flush=True)
    if detector is not None:
        while True:
            ready, _, _ = select.select([0, 3], [], [])
            if 3 in ready:
                chunk = os.read(3, 4096)
                if not chunk or detector.feed(chunk):
                    # Closing AGI stdout interrupts STREAM FILE. The dialplan
                    # then executes Hangup, releasing the gateway channel.
                    if chunk:
                        print("Case Files: Panasonic disconnect cadence detected", file=sys.stderr)
                    raise EOFError
            if 0 in ready:
                break
    line = sys.stdin.readline()
    match = re.match(r"200 result=(-?\d+)", line)
    if not match or int(match[1]) < 0:
        raise EOFError
    return line

def play(key):
    if agi(f'STREAM FILE {ROOT / key} ""').split()[1] != "result=0":
        raise EOFError

def decode(model, pcm, words):
    import vosk
    rec = vosk.KaldiRecognizer(model, 16000, json.dumps([*words, "[unk]"]))
    rec.SetWords(True)
    rec.AcceptWaveform(pcm)
    data = json.loads(rec.FinalResult())
    if data.get("text") in words and min((w["conf"] for w in data.get("result", [])), default=0) >= .65:
        return data["text"]

def ask(model, prompt, words):
    for attempt in range(3):
        if attempt:
            play("retry")
        play(prompt)
        with tempfile.TemporaryDirectory(dir="/dev/shm") as d:
            path = d + "/answer"
            agi(f'RECORD FILE {path} wav "" 4500 0 BEEP s=2')
            audio = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-i", path+".wav",
                "-ac", "1", "-ar", "16000", "-f", "s16le", "-"], capture_output=True, timeout=8)
            answer = decode(model, audio.stdout, words) if audio.returncode == 0 else None
        if answer:
            return answer
    play("bye")
    raise EOFError

def stream(n, offset, prefix):
    line = agi(f'STREAM FILE {ROOT / "media" / f"{prefix}-{n}"} "" {offset}')
    if line.split()[1] != "result=0" or "SUCCESS" not in agi("GET VARIABLE PLAYBACKSTATUS"):
        raise EOFError

def listen_season(path, speak, listen, playback=None, clock=time.monotonic, key="one"):
    _, prefix, _, _, _, titles = SHOWS[key]
    if playback is None:
        playback = lambda n, offset: stream(n, offset, prefix)
    n, position = json.loads(path.read_text()) if path and path.exists() else (1, 0)

    def save(number, samples):
        if path:
            temp = path.with_suffix(".new")
            temp.write_text(json.dumps([number, samples]))
            temp.replace(path)

    finished = n > len(titles)
    choice = listen("again" if finished else "choice",
                    ([] if finished else ["continue"]) + ["start over", "change name"])
    if choice == "change name":
        return True
    if choice == "start over":
        n, position = 1, 0
        save(n, position)
    while n <= len(titles):
        media = ROOT / "media" / f"{prefix}-{n}.ulaw"
        if not media.is_file() or media.stat().st_size < 8000:
            speak("missing")
            return False
        size = media.stat().st_size
        speak(f"show-{key}-{n}")
        offset = max(0, min(position, size) - 80000)
        started = clock()
        try:
            playback(n, offset)
        except (EOFError, BrokenPipeError, SystemExit):
            # AGI hangup can arrive before Asterisk reports its final sample.
            elapsed = int((clock() - started) * 8000)
            save(n, min(size, max(position, offset + elapsed)))
            raise
        n, position = n + 1, 0
        save(n, 0)
        if n <= len(titles):
            listen("between", ["next"])
    speak("done")
    return False

def bookmark(name, key):
    return STATE / f"{name}-{SHOWS[key][0]}.json" if name != "guest" else None


def main():
    global detector
    import vosk
    vosk.SetLogLevel(-1)
    for line in sys.stdin:
        if not line.strip():
            break
    if "--eagi" in sys.argv:
        detector = Disconnect()
    model = vosk.Model(str(ROOT / "model"))
    names = profiles()
    for _ in range(3):
        name = ask(model, "who", names)
        play("name-"+name)
        key = ask(model, "shows", list(SHOWS))
        path = bookmark(name, key)
        with tempfile.TemporaryFile(dir=STATE) if not path else path.with_suffix(".lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                play("busy")
                return
            if not listen_season(path, play, lambda p,w: ask(model,p,w), key=key):
                return

if __name__ == "__main__":
    if sys.argv[1:] and sys.argv[1] == "build":
        build()
    else:
        signal.signal(signal.SIGHUP, lambda *_: sys.exit(0))
        try:
            main()
        except (EOFError, BrokenPipeError):
            pass

