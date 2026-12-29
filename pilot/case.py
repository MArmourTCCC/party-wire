"""Local voice pilot. A bookmark is the first unfinished scene."""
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
    "again": "Case closed. Say start over, or change name.",
    "between": "Say next, or repeat.",
    "scene0": "Case one. The midnight broadcast. At midnight a thief took the silver microphone from the locked radio studio. Only two people had keys. The engineer and the singer. Both insist they were miles away, listening to the live show.",
    "scene1": "The engineer says he heard the presenter drop a cup. The singer says she heard the town clock strike twelve through the open window. The studio producer confirms both sounds happened in the room. But one of them never went out on the air.",
    "scene2": "Here is the broadcast log. Eleven fifty nine. A cup smashes beside the microphone. Eleven fifty nine and fifty seconds. The presenter closes the window microphone channel to play a record. Midnight. The town clock strikes. Only someone inside the studio could hear it.",
    "solve": "Who was inside? Say singer, engineer, or repeat.",
    "hint": "The sound of the cup went out live. Think about what happened to the other microphone.",
    "solved": "You solved it, detective. The singer heard the clock after the window microphone was switched off. Police found the silver microphone hidden in her violin case. Case closed.",
}
def profiles():
    return json.loads((ROOT / "profiles.json").read_text())

def build():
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

def run_case(path, speak, listen):
    scene = int(path.read_text()) if path and path.exists() else 0
    def save(number):
        if path:
            temp = path.with_suffix(".new")
            temp.write_text(str(number))
            temp.replace(path)
    choice = listen("again" if scene == 4 else "choice",
                    (["continue"] if scene != 4 else []) + ["start over", "change name"])
    if choice == "change name":
        return True
    if choice == "start over":
        scene = 0
        save(scene)
    for _ in range(18):
        speak("scene"+str(scene))
        if scene < 2:
            if listen("between", ["next", "repeat"]) == "next":
                scene += 1
                save(scene)
        else:
            answer = listen("solve", ["singer", "engineer", "repeat"])
            if answer == "singer":
                speak("solved")
                save(4)
                return False
            if answer == "engineer":
                speak("hint")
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
        path = STATE / (name+".txt") if name != "guest" else None
        with tempfile.TemporaryFile(dir=STATE) if not path else path.with_suffix(".lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                play("busy")
                return
            if not run_case(path, play, lambda p,w: ask(model,p,w)):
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
