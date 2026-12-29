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
if [[ ${1:-} == tone-fix ]]; then
  test -x "$root/run"
  grep -Fxq '; BEGIN CASE PILOT' "$dial"
  grep -Fxq '; END CASE PILOT' "$dial"
  sed -n '/^; BEGIN CASE PILOT$/,/^; END CASE PILOT$/p' "$dial" |
    grep -E '^ same => n,E?AGI\(/opt/partywire-case/run(,--eagi)?\)$' >/dev/null || {
    echo 'Expected installed pilot route missing' >&2
    exit 1
  }
  "$root/env/bin/python" -m py_compile case.py
  stamp=$(date +%s)
  cp -a "$dial" "$dial.case-$stamp"
  cp -a "$root/case.py" "$root/case.py.$stamp"
  cp -a "$root/run" "$root/run.$stamp"
  install -m 644 case.py "$root/case.py"
  printf '%s\n' '#!/bin/sh' 'exec /opt/partywire-case/env/bin/python /opt/partywire-case/case.py "$@"' > "$root/run"
  sed -i '/^; BEGIN CASE PILOT$/,/^; END CASE PILOT$/s|AGI(/opt/partywire-case/run)|EAGI(/opt/partywire-case/run,--eagi)|' "$dial"
  echo "Backup suffix: $stamp"
  asterisk -rx 'dialplan reload'
  asterisk -rx 'dialplan show 614@partywire-services'
  exit
fi
grep -Fxq '[partywire-services]' "$dial"
if sed '/^; BEGIN CASE PILOT$/,/^; END CASE PILOT$/d' "$dial" | grep -Eq '^[[:space:]]*exten[[:space:]]*=>[[:space:]]*614[[:space:]]*,'; then
  echo '614 already has an explicit route. Inspect it before proceeding.' >&2
  exit 1
fi
for exe in asterisk ffmpeg sox curl python3 runuser; do command -v "$exe"; done
# Use the daemon's effective UID, not the owner of the CLI or its socket.
detect_account() {
  local pid uid
  pid=$(systemctl show asterisk.service -p MainPID --value 2>/dev/null || true)
  if [[ ! $pid =~ ^[1-9][0-9]*$ ]]; then
    pid=$(pgrep -x asterisk || true)
  fi
  if [[ ! $pid =~ ^[1-9][0-9]*$ ]] || [[ $(cat "/proc/$pid/comm") != asterisk ]]; then
    echo "Cannot identify one Asterisk daemon. Set ASTERISK_USER explicitly." >&2
    return 1
  fi
  uid=$(awk '$1 == "Uid:" {print $3}' "/proc/$pid/status")
  [[ $uid =~ ^[0-9]+$ ]] || return 1
  id -nu "$uid"
}
pbx_user=${ASTERISK_USER:-$(detect_account)}
id "$pbx_user" >/dev/null
echo "Asterisk runtime account: $pbx_user"
voice=/opt/partywire/voices/en_US-lessac-medium.onnx
test -r "$voice" || { echo "Missing $voice"; exit 1; }
test "$#" -gt 0 || { echo "Supply one or more lowercase first names"; exit 1; }
umask 022
install -d -m 755 "$root"
install -d -o "$pbx_user" -g "$(id -gn "$pbx_user")" -m 700 "$root/state"
if [[ -n $(find "$root/state" -maxdepth 1 -type f ! -user "$pbx_user" -print -quit) ]]; then
  echo "Existing bookmarks belong to another account. Check $root/state before upgrading." >&2
  exit 1
fi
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
printf '%s\n' '#!/bin/sh' 'exec /opt/partywire-case/env/bin/python /opt/partywire-case/case.py "$@"' > run
chmod 755 run
runuser -u "$pbx_user" -- env/bin/python -c 'import vosk,case; m=vosk.Model(str(case.ROOT/"model")); assert all(m.vosk_model_find_word(n)>=0 for n in case.profiles()); assert open("who.ulaw","rb").read(1)'
cp -a "$dial" "$dial.case-$(date +%s)"
sed -i '/^; BEGIN CASE PILOT$/,/^; END CASE PILOT$/d' "$dial"
sed -i '/^\[partywire-services\]$/a ; BEGIN CASE PILOT\nexten => 614,1,Answer()\n same => n,EAGI(/opt/partywire-case/run,--eagi)\n same => n,Hangup()\n; END CASE PILOT' "$dial"
asterisk -rx 'dialplan reload'
asterisk -rx 'dialplan show 614@partywire-services'
