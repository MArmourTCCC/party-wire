#!/bin/bash
set -euo pipefail
cd /opt/partywire
root=/opt/partywire/var/case
old=/opt/partywire-case
dial=/etc/asterisk/extensions_partywire.conf
test "$(id -u)" = 0
test -f "$dial"
umask 022
exec 9>/run/partywire-case.lock
flock -n 9
idle() {
  asterisk -rx 'core show channels count' | grep -Eq '^[[:space:]]*0 active channels' || {
    echo "Wait for all calls to finish and retry." >&2
    exit 1
  }
}
idle
tmp=$(mktemp "$dial.tmp.XXXXXXXX")
stage=$(mktemp -d)
trap 'rm -f "$tmp"; rm -rf "$stage"' EXIT
cp -p "$dial" "$tmp"
cp -p "$dial" "$stage/original"
if [[ ${1:-} == remove ]]; then
  python3 pilot/routes.py "$tmp" remove
  sed -i '/^; BEGIN CASE PILOT$/,/^; END CASE PILOT$/d' "$tmp"
else
  python3 pilot/routes.py "$tmp" add
  if grep -Fxq '; BEGIN CASE PILOT' "$tmp"; then
    grep -Fxq '; END CASE PILOT' "$tmp"
    sed -i '/^; BEGIN CASE PILOT$/,/^; END CASE PILOT$/d' "$tmp"
  fi
  if grep -Eq '^[[:space:]]*exten[[:space:]]*=>[[:space:]]*614[[:space:]]*,' "$tmp"; then
    echo "Existing custom 614 route, stopping." >&2
    exit 1
  fi
  sed -i '/^\[partywire-services\]$/a ; BEGIN CASE PILOT\nexten => 614,1,Answer()\n same => n,EAGI(/opt/partywire/pilot/run,--eagi)\n same => n,Hangup()\n; END CASE PILOT' "$tmp"
  grep -Fq 'EAGI(/opt/partywire/pilot/run,--eagi)' "$tmp"
  if grep -Fq '/opt/partywire-case/' "$tmp"; then echo 'Extra legacy route found'; exit 1; fi
  pid=$(pgrep -x asterisk)
  [[ $pid =~ ^[1-9][0-9]*$ ]]
  user=$(id -nu "$(awk '$1=="Uid:" {print $3}' "/proc/$pid/status")")
  install -d -m 755 "$root"
  install -d -o partywire -m 755 "$root/media"
  install -d -o "$user" -m 700 "$root/state"
  if [[ ! -e "$root/installed" && -d $old ]]; then
    cp -a "$old/profiles.json" "$root/"
    if [[ ! -d $root/model ]]; then
      cp -a "$old/model" "$root/model.tmp.$$"
      mv "$root/model.tmp.$$" "$root/model"
    fi
    cp -an "$old/media/." "$root/media/"
  fi
  if [[ ! -f "$root/profiles.json" ]]; then
    venv/bin/python - "$@" <<'PY'
import sys,re,json
names=sys.argv[1:]
if not names or any(not re.fullmatch('[a-z]{2,24}', n) for n in names):
    sys.exit("Supply lowercase first names for a fresh installation")
with open('var/case/profiles.json','x') as f:
    json.dump(list(dict.fromkeys(names+['guest'])), f)
PY
  fi
  if [[ ! -f "$root/model/am/final.mdl" ]]; then
    curl -fLsS --retry 2 https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip -o "$stage/model.zip"
    echo "30f26242c4eb449f948e42cb302dd7a686cb29a3423a8367f99ff41780942498  $stage/model.zip" | sha256sum -c -
    python3 -m zipfile -e "$stage/model.zip" "$stage"
    test ! -e "$root/model"
    mv "$stage/vosk-model-small-en-us-0.15" "$root/model"
  fi
  venv/bin/python -m pip install 'vosk==0.3.45'
  chmod 755 pilot/run pilot/guard
  runuser -u partywire -- env PYTHONPATH=/opt/partywire /opt/partywire/venv/bin/python pilot/episodes.py "$root/media"
  venv/bin/python pilot/case.py build voices/en_US-lessac-medium.onnx "$stage"
  runuser -u "$user" -- venv/bin/python -c 'import sys; sys.path.insert(0,"pilot"); import guard,case,vosk; m=vosk.Model(str(case.ROOT/"model")); assert all(m.vosk_model_find_word(w)>=0 for w in case.profiles()+list(case.SHOWS))'
  idle
  cmp -s "$dial" "$stage/original" || { echo "Dialplan changed. Retry."; exit 1; }
  install -m 644 "$stage"/*.ulaw "$root/"
  if [[ ! -e "$root/installed" && -d $old ]]; then
    cp -a "$old/state/." "$root/state/"
    diff -qr "$old/state" "$root/state"
  fi
fi
backup="$dial.case-$(date +%s%N)"
cp -a "$dial" "$backup"
echo "Backup: $backup"
mv "$tmp" "$dial"
verify() {
  asterisk -rx 'dialplan reload' || return 1
  if [[ ${1:-} != remove ]]; then
    for ext in 610 611 612 613 614; do
      asterisk -rx "dialplan show $ext@partywire-services" | grep -F 'EAGI(/opt/partywire/pilot/' || return 1
    done
  fi
}
if ! verify "$@"; then
  cp -a "$backup" "$dial"
  asterisk -rx 'dialplan reload'
  echo "Verification failed, restored previous dialplan." >&2
  exit 1
fi
if [[ ${1:-} != remove ]]; then touch "$root/installed"; fi
