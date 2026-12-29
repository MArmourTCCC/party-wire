#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
root=/opt/partywire-case
dial=/etc/asterisk/extensions_partywire.conf
test "$(id -u)" = 0
if [[ ${1:-} == remove ]]; then
  sed -i '/^; BEGIN CASE PILOT$/,/^; END CASE PILOT$/d' "$dial"
  asterisk -rx 'dialplan reload'
  exit
fi
test -f "$dial"
grep -Fxq '[partywire-services]' "$dial"
if sed '/^; BEGIN CASE PILOT$/,/^; END CASE PILOT$/d' "$dial" | grep -Eq '^[[:space:]]*exten[[:space:]]*=>[[:space:]]*614[[:space:]]*,'; then
  echo '614 already has an explicit route. Inspect it before proceeding.' >&2
  exit 1
fi
for exe in asterisk ffmpeg curl python3; do command -v "$exe"; done
id asterisk
voice=/opt/partywire/voices/en_US-lessac-medium.onnx
test -r "$voice" || { echo "Missing $voice"; exit 1; }
test "$#" -gt 0 || { echo "Supply one or more lowercase first names"; exit 1; }
umask 022
install -d -m 755 "$root"
install -d -o asterisk -g "$(id -gn asterisk)" -m 700 "$root/state"
install -m 644 episodes.py "$root/"
install -d -m 755 -o partywire "$root/media"
runuser -u partywire -- env PYTHONPATH=/opt/partywire /opt/partywire/venv/bin/python "$root/episodes.py" "$root/media"
install -m 644 case.py "$root/"
cd "$root"
python3 - "$@" <<'PY'
import sys,re,json
names=sys.argv[1:]
if any(not re.fullmatch('[a-z]{2,24}', n) for n in names):
    sys.exit("Names must use lowercase letters only")
with open('profiles.json','w') as f:
    json.dump(list(dict.fromkeys(names+['guest'])), f)
PY
python3 -m venv env
env/bin/python -m pip install 'vosk==0.3.45'
if [[ ! -f model/am/final.mdl ]]; then
  curl -fLsS --retry 2 https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip -o model.zip
  echo '30f26242c4eb449f948e42cb302dd7a686cb29a3423a8367f99ff41780942498  model.zip' | sha256sum -c -
  python3 -m zipfile -e model.zip .
  mv vosk-model-small-en-us-0.15 model
  rm model.zip
fi
/opt/partywire/venv/bin/python case.py build "$voice"
printf '%s\n' '#!/bin/sh' 'exec /opt/partywire-case/env/bin/python /opt/partywire-case/case.py' > run
chmod 755 run
runuser -u asterisk -- env/bin/python -c 'import vosk,case; m=vosk.Model(str(case.ROOT/"model")); assert all(m.vosk_model_find_word(n)>=0 for n in case.profiles()); assert open("who.ulaw","rb").read(1)'
cp -a "$dial" "$dial.case-$(date +%s)"
sed -i '/^; BEGIN CASE PILOT$/,/^; END CASE PILOT$/d' "$dial"
sed -i '/^\[partywire-services\]$/a ; BEGIN CASE PILOT\nexten => 614,1,Answer()\n same => n,AGI(/opt/partywire-case/run)\n same => n,Hangup()\n; END CASE PILOT' "$dial"
asterisk -rx 'dialplan reload'
asterisk -rx 'dialplan show 614@partywire-services'
