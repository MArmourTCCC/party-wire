"""Local voice pilot. Play the original podcast audio with independent bookmarks."""
import time
from episodes import TITLES
import fcntl
import json
import re
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STATE = ROOT / "state"
PROMPTS = {
    "who": "Welcome to the Case Files. After the beep, say your first name, or say guest.",
    "retry": "I missed that. Try again after the beep.",
    "bye": "Let's try again another time. Goodbye.",
    "busy": "That detective is already on the case. Please call back later.",
    "choice": "Say continue, start over, or change name.",
    "again": "You finished the season. Say start over, or change name.",
    "between": "Say next to keep listening, or hang up and call back later.",
    "done": "That was the last episode of Young Ben Franklin. Thanks for listening.",
    "missing": "This episode is unavailable. Please try again later.",
}
def profiles():
    return json.loads((ROOT / "profiles.json").read_text())

def build():
    for n, title in enumerate(TITLES, 1):
        PROMPTS[f"intro-{n}"] = f"Young Ben Franklin. Season two. Episode {n}. {title}."
    for name in profiles():
        PROMPTS["name-" + name] = "Detective " + name + "."
    for key, text in PROMPTS.items():
        with tempfile.TemporaryDirectory() as d:
            wav = d + "/prompt.wav"
            subprocess.run([sys.executable, "-m", "piper", "-m", sys.argv[2], "-f", wav],
                           input=text.encode(), check=True)
            subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", wav, "-ar", "8000",
                            "-ac", "1", "-f", "mulaw", str(ROOT / (key + ".ulaw"))], check=True)

def agi(cmd):
    print(cmd, flush=True)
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

def stream(n, offset):
    line = agi(f'STREAM FILE {ROOT / "media" / f"ben-s2-{n}"} "" {offset}')
    if line.split()[1] != "result=0" or "SUCCESS" not in agi("GET VARIABLE PLAYBACKSTATUS"):
        raise EOFError

def listen_season(path, speak, listen, playback=stream, clock=time.monotonic):
    n, position = json.loads(path.read_text()) if path and path.exists() else (1, 0)

    def save(number, samples):
        if path:
            temp = path.with_suffix(".new")
            temp.write_text(json.dumps([number, samples]))
            temp.replace(path)

    finished = n > len(TITLES)
    choice = listen("again" if finished else "choice",
                    ([] if finished else ["continue"]) + ["start over", "change name"])
    if choice == "change name":
        return True
    if choice == "start over":
        n, position = 1, 0
        save(n, position)
    while n <= len(TITLES):
        media = ROOT / "media" / f"ben-s2-{n}.ulaw"
        if not media.is_file() or media.stat().st_size < 8000:
            speak("missing")
            return False
        size = media.stat().st_size
        speak(f"intro-{n}")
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
        if n <= len(TITLES):
            listen("between", ["next"])
    speak("done")
    return False

def main():
    import vosk
    vosk.SetLogLevel(-1)
    for line in sys.stdin:
        if not line.strip():
            break
    model = vosk.Model(str(ROOT / "model"))
    names = profiles()
    for _ in range(3):
        name = ask(model, "who", names)
        play("name-"+name)
        path = STATE / (name+"-ben2.json") if name != "guest" else None
        with tempfile.TemporaryFile(dir=STATE) if not path else path.with_suffix(".lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                play("busy")
                return
            if not listen_season(path, play, lambda p,w: ask(model,p,w)):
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
